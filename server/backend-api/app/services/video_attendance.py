"""Session-scoped video attendance processing service (#645)."""

from __future__ import annotations

import asyncio
import base64
import binascii
from datetime import datetime, timedelta, timezone
from io import BytesIO
import re
import secrets
import time
from typing import Any, Dict, List, Optional

from bson import ObjectId
from bson import errors as bson_errors
from fastapi import HTTPException
from PIL import Image
from pymongo import ReturnDocument
import structlog

from app.core.config import (
    ML_CONFIDENT_THRESHOLD,
    ML_UNCERTAIN_THRESHOLD,
    VIDEO_MAX_DURATION_MS,
    VIDEO_MAX_FRAMES_PER_REQUEST,
    VIDEO_MAX_FRAME_BYTES,
    VIDEO_MAX_TOTAL_BYTES,
    VIDEO_PROCESSING_TIMEOUT_SECONDS,
    VIDEO_SESSION_TTL_MINUTES,
)
from app.schemas.video_attendance import (
    FrameProcessingStatus,
    StudentVideoResult,
    VideoBatchSummary,
    VideoFrameInput,
    VideoFramesProcessRequest,
    VideoFramesProcessResponse,
    VideoProcessingLimits,
    VideoSessionResponse,
)
from app.services import ml_client as ml_client_module
from app.services.attendance_ledger import is_subject_teacher
from app.services.ml_client import (
    MLServiceError,
    MLTimeoutError,
    MLUnavailableError,
)
from app.utils.file_security import file_validator

logger = structlog.get_logger(__name__)

_DATA_URL_RE = re.compile(r"^data:([^;,]+);base64,", re.IGNORECASE)
_ALLOWED_VIDEO_FRAME_MIMES = frozenset({"image/jpeg", "image/png"})
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_USER_INPUT_ML_ERRORS = frozenset(
    {"NO_FACE_FOUND", "MULTIPLE_FACES_FOUND", "FACE_TOO_SMALL"}
)


def get_video_processing_limits() -> VideoProcessingLimits:
    return VideoProcessingLimits(
        max_frames_per_request=VIDEO_MAX_FRAMES_PER_REQUEST,
        max_frame_bytes=VIDEO_MAX_FRAME_BYTES,
        max_total_bytes=VIDEO_MAX_TOTAL_BYTES,
        max_duration_ms=VIDEO_MAX_DURATION_MS,
        processing_timeout_seconds=VIDEO_PROCESSING_TIMEOUT_SECONDS,
        allowed_mime_types=sorted(_ALLOWED_VIDEO_FRAME_MIMES),
    )


def _parse_object_id(value: str, field_name: str) -> ObjectId:
    try:
        return ObjectId(value)
    except (bson_errors.InvalidId, TypeError):
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}")


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _session_to_response(doc: Dict[str, Any]) -> VideoSessionResponse:
    return VideoSessionResponse(
        session_id=doc["session_id"],
        subject_id=str(doc["subject_id"]),
        status=doc["status"],
        created_at=_ensure_utc(doc["created_at"]),
        expires_at=_ensure_utc(doc["expires_at"]),
        closed_at=_ensure_utc(doc["closed_at"]) if doc.get("closed_at") else None,
        limits=get_video_processing_limits(),
    )


async def create_video_session(
    db: Any,
    *,
    teacher_id: ObjectId,
    subject_id: str,
    ttl_minutes: Optional[int] = None,
) -> VideoSessionResponse:
    subject_oid = _parse_object_id(subject_id, "subject_id")
    subject = await db.subjects.find_one(
        {"_id": subject_oid},
        {"professor_ids": 1, "teacher_id": 1},
    )
    if not subject:
        raise HTTPException(status_code=404, detail="Subject not found")
    if not is_subject_teacher(subject, teacher_id):
        raise HTTPException(
            status_code=403, detail="You do not have access to this subject"
        )

    now = datetime.now(timezone.utc)
    effective_ttl = (
        ttl_minutes if ttl_minutes is not None else VIDEO_SESSION_TTL_MINUTES
    )
    session_doc = {
        "session_id": f"vid_{secrets.token_urlsafe(16)}",
        "subject_id": subject_oid,
        "teacher_id": teacher_id,
        "status": "active",
        "created_at": now,
        "expires_at": now + timedelta(minutes=effective_ttl),
        "closed_at": None,
    }
    await db.attendance_sessions.insert_one(session_doc)
    logger.info(
        "video_session_created",
        session_id=session_doc["session_id"],
        subject_id=str(subject_oid),
        teacher_id=str(teacher_id),
        ttl_minutes=effective_ttl,
    )
    return _session_to_response(session_doc)


async def close_video_session(
    db: Any,
    *,
    teacher_id: ObjectId,
    session_id: str,
) -> VideoSessionResponse:
    session = await db.attendance_sessions.find_one({"session_id": session_id})
    if not session:
        raise HTTPException(
            status_code=404, detail="Video attendance session not found"
        )
    if str(session.get("teacher_id")) != str(teacher_id):
        raise HTTPException(
            status_code=403, detail="You do not own this video attendance session"
        )

    if session.get("status") == "closed":
        return _session_to_response(session)

    now = datetime.now(timezone.utc)
    updated = await db.attendance_sessions.find_one_and_update(
        {"session_id": session_id, "teacher_id": teacher_id, "status": "active"},
        {"$set": {"status": "closed", "closed_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    if updated is None:
        refreshed = await db.attendance_sessions.find_one({"session_id": session_id})
        if not refreshed:
            raise HTTPException(
                status_code=404, detail="Video attendance session not found"
            )
        return _session_to_response(refreshed)

    logger.info(
        "video_session_closed",
        session_id=session_id,
        subject_id=str(updated["subject_id"]),
        teacher_id=str(teacher_id),
    )
    return _session_to_response(updated)


async def _get_authorized_active_session(
    db: Any,
    *,
    teacher_id: ObjectId,
    session_id: str,
    subject_oid: ObjectId,
) -> tuple[Dict[str, Any], Dict[str, Any]]:
    session = await db.attendance_sessions.find_one({"session_id": session_id})
    if not session:
        raise HTTPException(
            status_code=404, detail="Video attendance session not found"
        )

    if str(session.get("teacher_id")) != str(teacher_id):
        raise HTTPException(
            status_code=403, detail="You do not own this video attendance session"
        )

    if str(session.get("subject_id")) != str(subject_oid):
        raise HTTPException(
            status_code=409, detail="Session does not belong to the requested subject"
        )

    subject = await db.subjects.find_one(
        {"_id": subject_oid},
        {"professor_ids": 1, "teacher_id": 1, "students": 1},
    )
    if not subject:
        raise HTTPException(status_code=404, detail="Subject not found")
    if not is_subject_teacher(subject, teacher_id):
        raise HTTPException(
            status_code=403, detail="You do not have access to this subject"
        )

    if session.get("status") != "active":
        raise HTTPException(
            status_code=409, detail="Video attendance session is closed"
        )

    expires_at = session.get("expires_at")
    if expires_at is not None and _ensure_utc(expires_at) <= datetime.now(timezone.utc):
        raise HTTPException(
            status_code=409, detail="Video attendance session has expired"
        )

    return session, subject


def _detect_jpeg_or_png(raw_bytes: bytes) -> Optional[str]:
    if raw_bytes.startswith(_JPEG_MAGIC):
        return "image/jpeg"
    if raw_bytes.startswith(_PNG_MAGIC):
        return "image/png"
    return None


def _decode_and_sanitize_frames(
    frames: List[VideoFrameInput],
) -> List[tuple[int, str]]:
    max_b64_chars = ((VIDEO_MAX_FRAME_BYTES + 2) // 3) * 4 + 4
    total_decoded_bytes = 0
    sanitized_frames: List[tuple[int, str]] = []

    for idx, frame in enumerate(frames):
        frame_idx = frame.frame_index if frame.frame_index is not None else idx
        raw_input = frame.image_base64.strip()
        declared_mime: Optional[str] = None

        data_match = _DATA_URL_RE.match(raw_input)
        if data_match:
            declared_mime = data_match.group(1).lower()
            if declared_mime == "image/jpg":
                declared_mime = "image/jpeg"
            if declared_mime not in _ALLOWED_VIDEO_FRAME_MIMES:
                raise HTTPException(
                    status_code=400,
                    detail="Unsupported media type; only JPEG and PNG are allowed",
                )
            b64_payload = raw_input[data_match.end() :].strip()
        elif raw_input.lower().startswith("data:"):
            raise HTTPException(
                status_code=400,
                detail="Unsupported media type; only JPEG and PNG are allowed",
            )
        else:
            b64_payload = raw_input

        if not b64_payload:
            raise HTTPException(status_code=400, detail="Empty frame payload")

        if len(b64_payload) > max_b64_chars:
            raise HTTPException(
                status_code=413,
                detail="Frame exceeds maximum allowed size",
            )

        try:
            raw_bytes = base64.b64decode(b64_payload, validate=True)
        except (ValueError, binascii.Error):
            raise HTTPException(status_code=400, detail="Invalid base64 frame payload")

        frame_size = len(raw_bytes)
        if frame_size > VIDEO_MAX_FRAME_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Frame exceeds maximum allowed size",
            )

        total_decoded_bytes += frame_size
        if total_decoded_bytes > VIDEO_MAX_TOTAL_BYTES:
            raise HTTPException(
                status_code=413,
                detail="Total decoded frame payload exceeds maximum allowed size",
            )

        detected_mime = _detect_jpeg_or_png(raw_bytes)
        if detected_mime not in _ALLOWED_VIDEO_FRAME_MIMES:
            raise HTTPException(
                status_code=400,
                detail="Unsupported image format; only JPEG and PNG are allowed",
            )
        if declared_mime is not None and declared_mime != detected_mime:
            raise HTTPException(
                status_code=400,
                detail="Declared image MIME type does not match frame payload",
            )

        img_props = file_validator.validate_image_properties(raw_bytes)
        if not img_props.get("valid"):
            raise HTTPException(
                status_code=400,
                detail=img_props.get("error", "Invalid image frame"),
            )

        try:
            with Image.open(BytesIO(raw_bytes)) as img:
                img.verify()

            with Image.open(BytesIO(raw_bytes)) as img:
                img.load()
                if detected_mime == "image/jpeg":
                    if img.mode in ("RGB", "L"):
                        clean_image = Image.new(img.mode, img.size)
                        clean_image.paste(img, (0, 0))
                    else:
                        converted = img.convert("RGB")
                        try:
                            clean_image = Image.new("RGB", converted.size)
                            clean_image.paste(converted, (0, 0))
                        finally:
                            converted.close()
                else:
                    if img.mode in ("RGBA", "LA", "RGB", "L"):
                        clean_image = Image.new(img.mode, img.size)
                        clean_image.paste(img, (0, 0))
                    elif img.mode == "P" and "transparency" in img.info:
                        converted = img.convert("RGBA")
                        try:
                            clean_image = Image.new("RGBA", converted.size)
                            clean_image.paste(converted, (0, 0))
                        finally:
                            converted.close()
                    else:
                        converted = img.convert("RGB")
                        try:
                            clean_image = Image.new("RGB", converted.size)
                            clean_image.paste(converted, (0, 0))
                        finally:
                            converted.close()

                try:
                    output = BytesIO()
                    if detected_mime == "image/jpeg":
                        clean_image.save(
                            output, format="JPEG", quality=85, optimize=True
                        )
                    else:
                        clean_image.save(output, format="PNG", optimize=True)
                    clean_bytes = output.getvalue()
                finally:
                    clean_image.close()
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=400, detail="Corrupt or unreadable image")

        if not clean_bytes:
            raise HTTPException(status_code=400, detail="Corrupt or unreadable image")

        clean_b64 = base64.b64encode(clean_bytes).decode("ascii")
        sanitized_frames.append((frame_idx, clean_b64))
        del raw_bytes, clean_bytes

    return sanitized_frames


def _classify_ml_exception(exc: Exception) -> str:
    if isinstance(exc, (MLTimeoutError, asyncio.TimeoutError)):
        return "timeout"
    if isinstance(exc, MLServiceError) and getattr(exc, "reason", None) == "ml_timeout":
        return "timeout"
    return "ml_unavailable"


async def process_video_frames(
    db: Any,
    *,
    teacher_id: ObjectId,
    session_id: str,
    payload: VideoFramesProcessRequest,
) -> VideoFramesProcessResponse:
    started_at = time.monotonic()
    subject_oid = _parse_object_id(payload.subject_id, "subject_id")

    _, subject = await _get_authorized_active_session(
        db,
        teacher_id=teacher_id,
        session_id=session_id,
        subject_oid=subject_oid,
    )

    sanitized_frames: List[tuple[int, str]] = []
    try:
        sanitized_frames = _decode_and_sanitize_frames(payload.frames)

        student_user_ids = [
            s["student_id"]
            for s in subject.get("students", [])
            if s.get("verified", False)
        ]

        students_with_embeddings: List[Dict[str, Any]] = []
        users_by_id: Dict[str, Dict[str, Any]] = {}
        if student_user_ids:
            students_cursor = db.students.find(
                {
                    "userId": {"$in": student_user_ids},
                    "verified": True,
                    "face_embeddings": {"$exists": True, "$ne": []},
                }
            )
            students_with_embeddings = await students_cursor.to_list(length=500)

            users_cursor = db.users.find(
                {"_id": {"$in": student_user_ids}},
                {"name": 1, "roll": 1},
            )
            for user_doc in await users_cursor.to_list(length=500):
                users_by_id[str(user_doc["_id"])] = user_doc

        enrolled_info: Dict[str, Dict[str, str]] = {}
        for sid in student_user_ids:
            sid_str = str(sid)
            user_doc = users_by_id.get(sid_str, {})
            enrolled_info[sid_str] = {
                "name": user_doc.get("name") or "Unknown",
                "roll": user_doc.get("roll") or "",
            }
        for student_doc in students_with_embeddings:
            sid_str = str(student_doc["userId"])
            existing = enrolled_info.get(sid_str, {"name": "Unknown", "roll": ""})
            enrolled_info[sid_str] = {
                "name": student_doc.get("name") or existing["name"],
                "roll": existing["roll"],
            }

        candidate_embeddings = [
            {
                "student_id": str(student_doc["userId"]),
                "embeddings": student_doc["face_embeddings"],
            }
            for student_doc in students_with_embeddings
        ]

        # Track per-student observations across processed frames.
        observations: Dict[str, Dict[str, Any]] = {
            sid: {
                "verified_best": None,
                "low_conf_best": None,
                "mismatch_best": None,
                "liveness_failed_best": None,
                "frames_seen": set(),
            }
            for sid in enrolled_info
        }

        frame_results: List[FrameProcessingStatus] = []
        frames_processed = 0
        unmatched_faces_count = 0
        failure_error_class: Optional[str] = None
        deadline = started_at + VIDEO_PROCESSING_TIMEOUT_SECONDS
        batch_confident_threshold = min(
            ML_CONFIDENT_THRESHOLD, max(0.0, 1.0 - ML_UNCERTAIN_THRESHOLD)
        )
        ml_service = ml_client_module.ml_client

        for pos, (frame_idx, clean_b64) in enumerate(sanitized_frames):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                failure_error_class = "timeout"
                for rem_idx, _ in sanitized_frames[pos:]:
                    frame_results.append(
                        FrameProcessingStatus(
                            frame_index=rem_idx,
                            status="timeout",
                            error_class="timeout",
                        )
                    )
                break

            try:
                detect_resp = await asyncio.wait_for(
                    ml_service.detect_faces(
                        image_base64=clean_b64,
                        min_face_area_ratio=0.01,
                        num_jitters=3,
                        model="hog",
                        timeout=remaining,
                    ),
                    timeout=remaining,
                )
                if not detect_resp.get("success", True):
                    err_code = detect_resp.get("error_code")
                    if err_code not in _USER_INPUT_ML_ERRORS:
                        raise MLUnavailableError("ML face detection failed")
                    faces: List[Dict[str, Any]] = []
                else:
                    faces = detect_resp.get("faces", []) or []

                faces_with_emb = [
                    face for face in faces if face.get("embedding") is not None
                ]
                matches: List[Dict[str, Any]] = []
                if faces_with_emb and candidate_embeddings:
                    remaining_after_detect = deadline - time.monotonic()
                    if remaining_after_detect <= 0:
                        raise MLTimeoutError("Video processing timeout exceeded")
                    match_resp = await asyncio.wait_for(
                        ml_service.batch_match(
                            detected_faces=[
                                {"embedding": face["embedding"]}
                                for face in faces_with_emb
                            ],
                            candidate_embeddings=candidate_embeddings,
                            confident_threshold=batch_confident_threshold,
                            uncertain_threshold=ML_UNCERTAIN_THRESHOLD,
                            timeout=remaining_after_detect,
                        ),
                        timeout=remaining_after_detect,
                    )
                    if not match_resp.get("success", True):
                        raise MLUnavailableError("ML batch match failed")
                    matches = match_resp.get("matches", []) or []

                frame_liveness_failed = 0
                frame_mismatch = 0
                match_by_pos = {
                    m.get("face_index", i): m for i, m in enumerate(matches)
                }

                emb_cursor = 0
                for face in faces:
                    is_live = face.get("is_live")
                    if face.get("embedding") is not None and candidate_embeddings:
                        match_data = match_by_pos.get(emb_cursor, {})
                        emb_cursor += 1
                    else:
                        match_data = {}

                    matched_sid = match_data.get("student_id")
                    distance = match_data.get("distance")
                    if distance is not None:
                        distance = float(distance)

                    if is_live is False:
                        frame_liveness_failed += 1
                        if (
                            matched_sid
                            and matched_sid in observations
                            and distance is not None
                            and distance < ML_UNCERTAIN_THRESHOLD
                        ):
                            obs = observations[matched_sid]
                            obs["frames_seen"].add(frame_idx)
                            prev = obs["liveness_failed_best"]
                            if prev is None or distance < prev["distance"]:
                                obs["liveness_failed_best"] = {
                                    "distance": distance,
                                    "liveness_passed": False,
                                }
                        continue

                    if (
                        matched_sid
                        and matched_sid in observations
                        and distance is not None
                        and distance < ML_UNCERTAIN_THRESHOLD
                    ):
                        obs = observations[matched_sid]
                        obs["frames_seen"].add(frame_idx)
                        if is_live is None or distance >= ML_CONFIDENT_THRESHOLD:
                            prev = obs["low_conf_best"]
                            if prev is None or distance < prev["distance"]:
                                obs["low_conf_best"] = {
                                    "distance": distance,
                                    "liveness_passed": is_live,
                                }
                        else:
                            prev = obs["verified_best"]
                            if prev is None or distance < prev["distance"]:
                                obs["verified_best"] = {
                                    "distance": distance,
                                    "liveness_passed": True,
                                }
                    else:
                        frame_mismatch += 1
                        unmatched_faces_count += 1
                        if (
                            matched_sid
                            and matched_sid in observations
                            and distance is not None
                        ):
                            obs = observations[matched_sid]
                            obs["frames_seen"].add(frame_idx)
                            prev = obs["mismatch_best"]
                            if prev is None or distance < prev["distance"]:
                                obs["mismatch_best"] = {
                                    "distance": distance,
                                    "liveness_passed": is_live,
                                }

                frames_processed += 1
                frame_results.append(
                    FrameProcessingStatus(
                        frame_index=frame_idx,
                        status="ok",
                        faces_detected=len(faces),
                        liveness_failed_count=frame_liveness_failed,
                        mismatch_count=frame_mismatch,
                    )
                )

            except (
                MLTimeoutError,
                asyncio.TimeoutError,
                MLUnavailableError,
                MLServiceError,
                RuntimeError,
            ) as exc:
                failure_error_class = _classify_ml_exception(exc)
                for rem_idx, _ in sanitized_frames[pos:]:
                    frame_results.append(
                        FrameProcessingStatus(
                            frame_index=rem_idx,
                            status=failure_error_class,
                            error_class=failure_error_class,
                        )
                    )
                break

        processing_time_ms = round((time.monotonic() - started_at) * 1000, 2)
        frames_submitted = len(sanitized_frames)
        frames_failed = frames_submitted - frames_processed

        if frames_processed == 0 and failure_error_class is not None:
            logger.warning(
                "video_frames_processing_failed",
                session_id=session_id,
                subject_id=str(subject_oid),
                teacher_id=str(teacher_id),
                frames_submitted=frames_submitted,
                frames_processed=0,
                frames_failed=frames_failed,
                technical_status=failure_error_class,
                error_class=failure_error_class,
                processing_time_ms=processing_time_ms,
            )
            status_code = 504 if failure_error_class == "timeout" else 503
            detail_msg = (
                "ML processing timed out"
                if failure_error_class == "timeout"
                else "ML service unavailable"
            )
            raise HTTPException(
                status_code=status_code,
                detail={
                    "message": detail_msg,
                    "error_class": failure_error_class,
                    "technical_status": failure_error_class,
                    "attendance_written": False,
                },
            )

        technical_status = "partial" if failure_error_class is not None else "ok"

        student_results: List[StudentVideoResult] = []
        counts = {
            "verified": 0,
            "low_confidence": 0,
            "mismatch": 0,
            "liveness_failed": 0,
            "not_seen": 0,
        }

        for sid, info in enrolled_info.items():
            obs = observations[sid]
            verified_best = obs["verified_best"]
            low_conf_best = obs["low_conf_best"]
            liveness_failed_best = obs["liveness_failed_best"]
            mismatch_best = obs["mismatch_best"]
            frames_seen = len(obs["frames_seen"])

            if verified_best is not None and liveness_failed_best is None:
                outcome = "verified"
                chosen = verified_best
                review_required = False
            elif verified_best is not None and liveness_failed_best is not None:
                outcome = "low_confidence"
                chosen = verified_best
                review_required = True
            elif low_conf_best is not None:
                outcome = "low_confidence"
                chosen = low_conf_best
                review_required = True
            elif liveness_failed_best is not None:
                outcome = "liveness_failed"
                chosen = liveness_failed_best
                review_required = True
            elif mismatch_best is not None:
                outcome = "mismatch"
                chosen = mismatch_best
                review_required = True
            else:
                outcome = "not_seen"
                chosen = None
                review_required = False

            counts[outcome] += 1
            distance_val = round(chosen["distance"], 4) if chosen is not None else None
            confidence_val = (
                round(max(0.0, 1.0 - chosen["distance"]), 3)
                if chosen is not None
                else None
            )
            student_results.append(
                StudentVideoResult(
                    student_id=sid,
                    name=info["name"],
                    roll=info["roll"],
                    outcome=outcome,
                    confidence=confidence_val,
                    distance=distance_val,
                    liveness_passed=(
                        chosen["liveness_passed"] if chosen is not None else None
                    ),
                    frames_seen=frames_seen,
                    review_required=review_required,
                )
            )

        summary = VideoBatchSummary(
            enrolled_count=len(enrolled_info),
            verified_count=counts["verified"],
            low_confidence_count=counts["low_confidence"],
            mismatch_count=counts["mismatch"],
            liveness_failed_count=counts["liveness_failed"],
            not_seen_count=counts["not_seen"],
            unmatched_faces_count=unmatched_faces_count,
            review_required=(
                technical_status != "ok"
                or counts["low_confidence"] > 0
                or counts["mismatch"] > 0
                or counts["liveness_failed"] > 0
            ),
        )

        logger.info(
            "video_frames_processed",
            session_id=session_id,
            subject_id=str(subject_oid),
            teacher_id=str(teacher_id),
            frames_submitted=frames_submitted,
            frames_processed=frames_processed,
            frames_failed=frames_failed,
            technical_status=technical_status,
            error_class=failure_error_class,
            processing_time_ms=processing_time_ms,
        )

        return VideoFramesProcessResponse(
            session_id=session_id,
            subject_id=str(subject_oid),
            technical_status=technical_status,
            error_class=failure_error_class,
            attendance_written=False,
            frames_submitted=frames_submitted,
            frames_processed=frames_processed,
            frames_failed=frames_failed,
            processing_time_ms=processing_time_ms,
            student_results=student_results,
            frame_results=frame_results,
            summary=summary,
        )
    finally:
        sanitized_frames.clear()
