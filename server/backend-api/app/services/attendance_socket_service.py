import asyncio
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie
from itertools import count
import logging
import secrets
import time
from datetime import datetime
from typing import Dict, List, Any

from fastapi import HTTPException
import socketio
from bson import ObjectId
from bson import errors as bson_errors

from app.core.config import ORIGINS, ML_CONFIDENT_THRESHOLD, ML_UNCERTAIN_THRESHOLD
from app.db.mongo import db
from app.services.attendance_ledger import record_marks
from app.utils.geo import calculate_distance
from app.utils.jwt_token import decode_jwt
from app.utils.school_time import school_today

logger = logging.getLogger(__name__)

# Initialize Socket.IO server
# cors_allowed_origins uses the same whitelist as the FastAPI CORS middleware
sio = socketio.AsyncServer(
    async_mode="asgi",
    cors_allowed_origins=ORIGINS,
    cors_credentials=True,
)

# In-memory storage for active sessions
# Key: session_id (str)
# Value: List of scan records
active_sessions: Dict[str, List[Dict[str, Any]]] = {}

# Teacher location cache (to avoid DB lookup on every scan)
# Key: session_id
# Value: { lat: float, lon: float, subjectIdx: str }
session_locations: Dict[str, Dict[str, Any]] = {}
_closing_sessions: set[str] = set()

# Per-connection rate limiting for process_frame
# Key: sid, Value: last_process_time (float)
_frame_last_processed: Dict[str, float] = {}
_MIN_FRAME_INTERVAL = 0.5  # ~2 FPS per client

# Authenticated socket identities captured at handshake (cookie/header/auth)
_socket_users: Dict[str, Dict[str, Any]] = {}

# Per-session lock serializing buffer flushes, joins, and stop_and_save_session
_session_save_locks: Dict[str, asyncio.Lock] = {}
_session_lock_refs: Dict[str, int] = {}
_session_generations: Dict[str, str] = {}
_GENERATION_EPOCH = secrets.token_hex(8)
_generation_counter = count(1)


def _next_generation_id() -> str:
    return f"{_GENERATION_EPOCH}:{next(_generation_counter)}"


_CLOSE_RECEIPT_TTL_SECONDS = 900
_MAX_CLOSE_RECEIPTS = 1000
_closed_session_receipts: Dict[tuple, Dict[str, Any]] = {}


def _prune_close_receipts(now: float | None = None) -> None:
    current = time.monotonic() if now is None else now
    expired_keys = [
        key
        for key, entry in _closed_session_receipts.items()
        if current - entry["closed_at"] > _CLOSE_RECEIPT_TTL_SECONDS
    ]
    for key in expired_keys:
        _closed_session_receipts.pop(key, None)
    while len(_closed_session_receipts) >= _MAX_CLOSE_RECEIPTS:
        oldest_key = next(iter(_closed_session_receipts))
        _closed_session_receipts.pop(oldest_key, None)


def _is_subject_teacher(subject: Dict[str, Any] | None, user_id: Any) -> bool:
    """Return True if user_id matches the subject's teacher_id or professor_ids."""
    if not isinstance(subject, dict) or user_id is None:
        return False
    normalized_user_id = str(user_id).strip()
    if not normalized_user_id:
        return False

    allowed_teachers: set[str] = set()
    professor_ids = subject.get("professor_ids")
    if isinstance(professor_ids, (list, tuple, set)):
        for pid in professor_ids:
            if pid is not None:
                normalized_pid = str(pid).strip()
                if normalized_pid:
                    allowed_teachers.add(normalized_pid)

    teacher_id = subject.get("teacher_id")
    if teacher_id is not None:
        normalized_teacher_id = str(teacher_id).strip()
        if normalized_teacher_id:
            allowed_teachers.add(normalized_teacher_id)

    return normalized_user_id in allowed_teachers


async def _authorize_session_control(
    auth_user: Dict[str, Any], subject_id: Any, owner_id: Any
) -> bool:
    if auth_user.get("role") == "admin":
        return True
    if subject_id and ObjectId.is_valid(str(subject_id)):
        subject = await db.subjects.find_one(
            {"_id": ObjectId(str(subject_id))},
            {"professor_ids": 1, "teacher_id": 1},
        )
        allowed_teachers = {
            str(pid) for pid in (subject or {}).get("professor_ids", [])
        }
        if subject and subject.get("teacher_id") is not None:
            allowed_teachers.add(str(subject["teacher_id"]))
        return str(auth_user["user_id"]) in allowed_teachers
    if owner_id:
        return str(auth_user["user_id"]) == str(owner_id)
    return True


@asynccontextmanager
async def _acquire_session_lock(session_id: str):
    lock = _session_save_locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _session_save_locks[session_id] = lock
    _session_lock_refs[session_id] = _session_lock_refs.get(session_id, 0) + 1
    try:
        async with lock:
            yield
    finally:
        remaining = _session_lock_refs.get(session_id, 1) - 1
        if remaining <= 0:
            _session_lock_refs.pop(session_id, None)
            if (
                not active_sessions.get(session_id)
                and session_id not in session_locations
                and _session_save_locks.get(session_id) is lock
            ):
                _session_save_locks.pop(session_id, None)
                _session_generations.pop(session_id, None)
        else:
            _session_lock_refs[session_id] = remaining


def _extract_token(environ, auth=None, data=None) -> str | None:
    if isinstance(data, dict) and data.get("token"):
        return data.get("token")
    if isinstance(auth, dict) and auth.get("token"):
        return auth.get("token")
    if isinstance(environ, dict):
        auth_header = environ.get("HTTP_AUTHORIZATION") or ""
        if auth_header.startswith("Bearer "):
            return auth_header.split(" ", 1)[1].strip()
        cookie_header = environ.get("HTTP_COOKIE")
        if cookie_header:
            cookies = SimpleCookie()
            cookies.load(cookie_header)
            for key in ("access_token", "token"):
                if key in cookies and cookies[key].value:
                    return cookies[key].value
    return None


def _authenticate_socket(sid, environ=None, auth=None, data=None) -> dict | None:
    token = _extract_token(environ, auth=auth, data=data)
    if token:
        try:
            payload = decode_jwt(token)
            if payload.get("type") == "access" and payload.get("user_id"):
                user = {
                    "user_id": str(payload["user_id"]),
                    "role": payload.get("role"),
                }
                _socket_users[sid] = user
                return user
        except Exception:
            return None
    return _socket_users.get(sid)


@sio.event
async def connect(sid, environ, auth=None):
    logger.info(f"Socket connected: {sid}")
    _authenticate_socket(sid, environ=environ, auth=auth)


@sio.event
async def disconnect(sid):
    logger.info(f"Socket disconnected: {sid}")
    _frame_last_processed.pop(sid, None)
    _socket_users.pop(sid, None)


@sio.on("join_session")
async def handle_join_session(sid, data):
    """
    Teacher joins a session room.
    Data: { sessionId, subjectId, latitude, longitude }
    """
    auth_user = _socket_users.get(sid)
    if not auth_user:
        await sio.emit("scan_error", {"message": "Authentication required"}, room=sid)
        return
    if auth_user.get("role") not in ("teacher", "admin"):
        await sio.emit("scan_error", {"message": "Forbidden"}, room=sid)
        return

    session_id = data.get("sessionId") if isinstance(data, dict) else None
    subject_id = data.get("subjectId") if isinstance(data, dict) else None

    if not session_id or not subject_id or not ObjectId.is_valid(str(subject_id)):
        await sio.emit(
            "scan_error", {"message": "Invalid session or subject ID"}, room=sid
        )
        return

    subject_oid = ObjectId(str(subject_id))
    subject = await db.subjects.find_one(
        {"_id": subject_oid}, {"professor_ids": 1, "teacher_id": 1}
    )
    if not subject:
        await sio.emit("scan_error", {"message": "Subject not found"}, room=sid)
        return

    if auth_user.get("role") != "admin" and not _is_subject_teacher(
        subject, auth_user.get("user_id")
    ):
        await sio.emit("scan_error", {"message": "Forbidden"}, room=sid)
        return

    if "latitude" in data and "longitude" in data:
        lat = float(data["latitude"])
        lon = float(data["longitude"])
    else:
        lat = 0.0
        lon = 0.0

    async with _acquire_session_lock(session_id):
        existing = session_locations.get(session_id)
        if existing is not None:
            same_subject = existing.get("subjectId") == str(subject_oid)
            same_teacher = existing.get("teacher_id") == str(auth_user["user_id"])
            if not same_subject or (
                auth_user.get("role") != "admin" and not same_teacher
            ):
                await sio.emit("scan_error", {"message": "Forbidden"}, room=sid)
                return {"ok": False, "message": "Forbidden"}

        await sio.enter_room(sid, session_id)

        if session_id not in session_locations and session_id not in active_sessions:
            _session_generations[session_id] = _next_generation_id()

        session_locations[session_id] = {
            "lat": lat,
            "lon": lon,
            "subjectId": str(subject_oid),
            "teacher_id": str(auth_user["user_id"]),
        }

        if session_id not in active_sessions:
            active_sessions[session_id] = []

        generation = _session_generations.get(session_id)

    logger.info(f"Teacher {sid} joined session {session_id} for subject {subject_id}")
    joined_payload = {"sessionId": session_id, "generation": generation}
    await sio.emit("session_joined", joined_payload, room=sid)
    return {"ok": True, **joined_payload}


@sio.on("student_scan")
async def handle_scan_qr(sid, data):
    """
    Student scans QR code.
    Data: { sessionId, studentId, latitude, longitude, timestamp }
    """
    session_id = data.get("sessionId")
    student_id = data.get("studentId")
    lat = data.get("latitude")
    lon = data.get("longitude")
    timestamp = data.get("timestamp", datetime.utcnow().isoformat())

    auth_user = _socket_users.get(sid)
    if not auth_user:
        await sio.emit("scan_error", {"message": "Authentication required"}, room=sid)
        return

    if not session_id or not student_id:
        await sio.emit("scan_error", {"message": "Invalid data"}, room=sid)
        return

    if auth_user.get("role") == "student" and str(auth_user["user_id"]) != str(
        student_id
    ):
        await sio.emit(
            "scan_error",
            {"message": "Forbidden: cannot scan for another student"},
            room=sid,
        )
        return

    if auth_user.get("role") not in ("student", "teacher", "admin"):
        await sio.emit("scan_error", {"message": "Forbidden"}, room=sid)
        return

    # Get session info
    session_info = session_locations.get(session_id)
    teacher_lat = session_info.get("lat") if session_info else 0
    teacher_lon = session_info.get("lon") if session_info else 0
    subject_id = session_info.get("subjectId") if session_info else None

    if (
        not subject_id
        or not ObjectId.is_valid(subject_id)
        or not ObjectId.is_valid(student_id)
    ):
        await sio.emit(
            "scan_error", {"message": "Invalid session or student ID"}, room=sid
        )
        return

    enrolled = await db.subjects.find_one(
        {"_id": ObjectId(subject_id), "students.student_id": ObjectId(student_id)},
        {"_id": 1},
    )
    if not enrolled:
        await sio.emit(
            "scan_error",
            {"message": "Student not enrolled in this subject"},
            room=sid,
        )
        return

    # 1. Proxy Calculation
    is_proxy = False
    proxy_distance = 0

    teacher_loc = session_locations.get(session_id)
    if teacher_loc and lat and lon:
        try:
            # Using standard util
            teacher_lat = teacher_loc["lat"]
            teacher_lon = teacher_loc["lon"]

            # Use utility function
            proxy_distance = calculate_distance(
                float(lat), float(lon), teacher_lat, teacher_lon
            )

            if proxy_distance > 50:
                is_proxy = True
        except Exception as e:
            logger.error(f"Error calculating distance: {e}")

    # 2. Deduplication and buffer append under session lock
    school_day = school_today().isoformat()
    scan_data = {
        "studentId": student_id,
        "timestamp": timestamp,
        "schoolDay": school_day,
        "location": {"lat": lat, "lon": lon},
        "status": "Proxy" if is_proxy else "Present",
        "distance": proxy_distance,
        "isProxy": is_proxy,
        "subjectId": subject_id,  # Needed for persistence
    }

    async with _acquire_session_lock(session_id):
        if session_id in _closing_sessions or session_id not in session_locations:
            await sio.emit(
                "scan_error", {"message": "Session is closing or closed"}, room=sid
            )
            return

        if session_id not in active_sessions:
            active_sessions[session_id] = []

        already_scanned = any(
            s["studentId"] == student_id and s.get("schoolDay") == school_day
            for s in active_sessions[session_id]
        )
        if already_scanned:
            scan_data["status"] = "Duplicate"
        else:
            active_sessions[session_id].append(scan_data)

    # 4. Emit event to room (Teacher receives this)
    student_info = await db.students.find_one(
        {"userId": ObjectId(str(student_id))}, {"name": 1, "roll": 1}
    )
    student_payload = {
        "id": str(student_id),
        "name": student_info.get("name", "Unknown") if student_info else "Unknown",
        "roll": student_info.get("roll", "") if student_info else "",
    }
    await sio.emit(
        "student_scanned",
        {
            **scan_data,
            "student": student_payload,
            "is_proxy_suspected": is_proxy,
        },
        room=session_id,
    )

    # Acknowledge to student that scan is queued in session buffer (not yet persisted)
    await sio.emit(
        "scan_ack",
        {"status": "queued", "buffered": True, "isProxy": is_proxy},
        room=sid,
    )


@sio.on("process_frame")
async def handle_process_frame(sid, data):
    """
    Teacher emits webcam frame for ML face recognition.
    Data: { session_id, image (base64), subject_id, token }
    """
    from app.services.ml_client import ml_client  # local import to avoid circular

    token = data.get("token")
    image_b64 = data.get("image")
    subject_id = data.get("subject_id")

    # 1. Authenticate
    if not token:
        await sio.emit("ml_error", {"message": "Missing token"}, room=sid)
        return

    try:
        payload = decode_jwt(token)
        if payload.get("type") != "access":
            await sio.emit("ml_error", {"message": "Unauthorized"}, room=sid)
            return

        user_id = payload.get("user_id")
        if not user_id:
            await sio.emit("ml_error", {"message": "Unauthorized"}, room=sid)
            return

        user = await db.users.find_one({"_id": ObjectId(user_id)})
        if not user or user.get("role") not in ["teacher", "admin"]:
            await sio.emit("ml_error", {"message": "Forbidden"}, room=sid)
            return

    except Exception as exc:
        logger.error(f"process_frame auth error: {exc}")
        await sio.emit("ml_error", {"message": "Auth failed"}, room=sid)
        return

    if not image_b64 or not subject_id:
        await sio.emit("ml_error", {"message": "Missing image or subject_id"}, room=sid)
        return

    # 2. Rate limiting
    now = time.time()
    last = _frame_last_processed.get(sid, 0.0)
    if now - last < _MIN_FRAME_INTERVAL:
        await sio.emit("frame_skipped", {"status": "rate_limited"}, room=sid)
        return
    _frame_last_processed[sid] = now

    matched_results = []
    unmatched_results = []

    try:
        # Strip data URL header if present
        if "," in image_b64:
            _, image_b64 = image_b64.split(",", 1)

        # Detect faces
        ml_response = await ml_client.detect_faces(
            image_base64=image_b64,
            min_face_area_ratio=0.01,
            num_jitters=3,
            model="hog",
        )

        if not ml_response.get("success"):
            await sio.emit(
                "ml_error",
                {"message": ml_response.get("error", "ML Error")},
                room=sid,
            )
            return

        faces = ml_response.get("faces", [])
        count = len(faces)

        await sio.emit(
            "processing_started",
            {"status": "processing", "matched": [], "pending": count},
            room=sid,
        )

        if count == 0:
            await sio.emit(
                "complete",
                {
                    "type": "complete",
                    "status": "complete",
                    "matched": [],
                    "unmatched": [],
                },
                room=sid,
            )
            return

        # Fetch subject and enrolled students
        try:
            subject_oid = ObjectId(subject_id)
            # Include teacher_id so primary owners match join_session authorization.
            subject = await db.subjects.find_one(
                {"_id": subject_oid},
                {"students": 1, "professor_ids": 1, "teacher_id": 1},
            )
        except bson_errors.InvalidId:
            subject = None

        if not subject:
            await sio.emit("ml_error", {"message": "Subject not found"}, room=sid)
            return

        if user.get("role") != "admin" and not _is_subject_teacher(subject, user_id):
            await sio.emit("ml_error", {"message": "Forbidden"}, room=sid)
            return

        student_user_ids = [
            s["student_id"]
            for s in subject.get("students", [])
            if s.get("verified", False)
        ]

        students_cursor = db.students.find(
            {
                "userId": {"$in": student_user_ids},
                "verified": True,
                "face_embeddings": {"$exists": True, "$ne": []},
            }
        )
        students_list = await students_cursor.to_list(length=500)

        candidate_embeddings = [
            {
                "student_id": str(s["userId"]),
                "embeddings": s["face_embeddings"],
            }
            for s in students_list
        ]

        for i, face in enumerate(faces):
            match_resp = await ml_client.match_faces(
                query_embedding=face["embedding"],
                candidate_embeddings=candidate_embeddings,
                threshold=ML_UNCERTAIN_THRESHOLD,
            )

            if not match_resp.get("success"):
                raise RuntimeError(match_resp.get("error", "ML match failed"))

            match_data = match_resp.get("match") or {}
            best_student_id = match_data.get("student_id")
            distance = match_data.get("distance", 1.0)
            confidence = match_data.get("confidence", 0.0)

            status_str = "unknown"
            student_details = None

            if best_student_id:
                if distance < ML_CONFIDENT_THRESHOLD:
                    status_str = "present"
                elif distance < ML_UNCERTAIN_THRESHOLD:
                    status_str = "uncertain"

                if status_str in ("present", "uncertain"):
                    matched_student = next(
                        (
                            s
                            for s in students_list
                            if str(s["userId"]) == best_student_id
                        ),
                        None,
                    )
                    if matched_student:
                        user_info = await db.users.find_one(
                            {"_id": matched_student["userId"]}, {"name": 1, "roll": 1}
                        )
                        student_details = {
                            "id": str(matched_student["userId"]),
                            "name": matched_student.get("name")
                            or (user_info.get("name") if user_info else "Unknown"),
                            "roll": user_info.get("roll") if user_info else "",
                        }

            is_live = face.get("is_live")
            if is_live is False:
                status_str = "spoof"
                student_details = None
            elif is_live is None:
                status_str = "unknown"
                student_details = None
                logger.warning(f"Face live check returned None (index {i})")

            result_item = {
                "box": {
                    "top": face["location"].get("top"),
                    "right": face["location"].get("right"),
                    "bottom": face["location"].get("bottom"),
                    "left": face["location"].get("left"),
                },
                "status": status_str,
                "distance": round(distance, 4) if best_student_id else None,
                "confidence": round(confidence, 3) if best_student_id else None,
                "student": student_details,
            }

            if status_str in ("present", "uncertain"):
                matched_results.append(result_item)
            else:
                unmatched_results.append(result_item)

            await sio.emit(
                "match_update",
                {"match": result_item, "pending": count - (i + 1)},
                room=sid,
            )

        await sio.emit(
            "complete",
            {
                "type": "complete",
                "status": "complete",
                "matched": matched_results,
                "unmatched": unmatched_results,
            },
            room=sid,
        )

    except Exception as exc:
        logger.error(f"Error processing frame for {sid}: {exc}", exc_info=True)
        await sio.emit("ml_error", {"message": f"Processing failed: {exc}"}, room=sid)
        await sio.emit(
            "complete",
            {
                "type": "complete",
                "status": "failed",
                "matched": matched_results,
                "unmatched": unmatched_results,
            },
            room=sid,
        )


@sio.on("end_session")
async def handle_end_session(sid, data):
    """
    Teacher ends an attendance session.
    Data: { sessionId }
    """
    auth_user = _socket_users.get(sid)
    if not auth_user:
        await sio.emit("scan_error", {"message": "Authentication required"}, room=sid)
        return {
            "ok": False,
            "status": "error",
            "message": "Authentication required",
            "status_code": 401,
        }
    if auth_user.get("role") not in ("teacher", "admin"):
        await sio.emit("scan_error", {"message": "Forbidden"}, room=sid)
        return {
            "ok": False,
            "status": "error",
            "message": "Forbidden",
            "status_code": 403,
        }

    session_id = data.get("sessionId") if isinstance(data, dict) else None
    requested_generation = data.get("generation") if isinstance(data, dict) else None
    if not session_id:
        return {
            "ok": False,
            "status": "error",
            "message": "Session ID is required",
            "status_code": 400,
        }

    session_info = session_locations.get(session_id)
    if not session_info:
        _prune_close_receipts()
        receipt = (
            _closed_session_receipts.get((session_id, requested_generation))
            if requested_generation is not None
            else None
        )
        if receipt is not None:
            if not await _authorize_session_control(
                auth_user, receipt.get("subjectId"), receipt.get("teacher_id")
            ):
                await sio.emit("scan_error", {"message": "Forbidden"}, room=sid)
                return {
                    "ok": False,
                    "status": "error",
                    "message": "Forbidden",
                    "status_code": 403,
                }
            return dict(receipt["result"])
        await sio.emit("scan_error", {"message": "Session not found"}, room=sid)
        return {
            "ok": False,
            "status": "error",
            "message": "Session not found",
            "status_code": 404,
        }

    expected_generation = _session_generations.get(session_id)

    if not await _authorize_session_control(
        auth_user, session_info.get("subjectId"), session_info.get("teacher_id")
    ):
        await sio.emit("scan_error", {"message": "Forbidden"}, room=sid)
        return {
            "ok": False,
            "status": "error",
            "message": "Forbidden",
            "status_code": 403,
        }

    if (
        requested_generation is not None
        and _session_generations.get(session_id) != requested_generation
    ):
        return {
            "ok": False,
            "status": "superseded",
            "message": "Session already closed",
            "details": "Session was replaced by a newer lifecycle.",
            "pending": 0,
        }

    if _session_generations.get(session_id) != expected_generation:
        if session_id not in session_locations and expected_generation is not None:
            _prune_close_receipts()
            receipt = _closed_session_receipts.get((session_id, expected_generation))
            if receipt is not None:
                return dict(receipt["result"])
        return {
            "ok": False,
            "status": "superseded",
            "message": "Session already closed",
            "details": "Session was replaced by a newer lifecycle.",
            "pending": 0,
        }

    logger.info(f"end_session requested for {session_id} by {sid}")
    result = await stop_and_save_session(session_id)
    if isinstance(result, dict) and not result.get("ok"):
        await sio.emit("session_save_error", result, room=sid)
        await sio.emit(
            "scan_error",
            {"message": result.get("details") or "Session not saved", **result},
            room=sid,
        )
    return result


async def _save_buffer(session_id, expected_generation=None):
    if expected_generation is None:
        expected_generation = _session_generations.get(session_id)
    async with _acquire_session_lock(session_id):
        if _session_generations.get(session_id) != expected_generation:
            return 0
        return await _save_buffer_unlocked(session_id)


async def _save_buffer_unlocked(session_id):
    buffer = active_sessions.get(session_id, [])
    batch = list(buffer)
    if not batch:
        return 0

    remove_ids = set()
    by_day = {}
    for scan in batch:
        subject = scan.get("subjectId") or session_locations.get(session_id, {}).get(
            "subjectId"
        )
        student_id = scan.get("studentId")
        if (
            not subject
            or not ObjectId.is_valid(str(subject))
            or not student_id
            or not ObjectId.is_valid(str(student_id))
        ):
            logger.warning(
                "Rejecting malformed buffered scan in session %s: "
                "subject=%s student=%s",
                session_id,
                subject,
                student_id,
            )
            remove_ids.add(id(scan))
            continue

        day = scan.get("schoolDay") or school_today().isoformat()
        by_day.setdefault((ObjectId(str(subject)), day), {}).setdefault(
            ObjectId(str(student_id)), scan
        )

    saved_count = 0
    first_reconciliation_error = None
    first_transient_error = None
    for (subject, day), scans in by_day.items():
        marks = {uid: not scan["isProxy"] for uid, scan in scans.items()}
        audit = {
            uid: {
                "sessionId": session_id,
                "timestamp": scan.get("timestamp"),
                "distance": scan.get("distance"),
                "isProxy": scan["isProxy"],
                "latitude": scan.get("location", {}).get("lat"),
                "longitude": scan.get("location", {}).get("lon"),
            }
            for uid, scan in scans.items()
        }
        try:
            await record_marks(
                db, subject, day, marks, method="socket", scan_audit=audit
            )
            for scan in scans.values():
                remove_ids.add(id(scan))
            saved_count += len(scans)
        except HTTPException as exc:
            if not (400 <= exc.status_code < 500):
                first_transient_error = first_transient_error or exc
                continue
            if exc.status_code == 409 and len(scans) == 1:
                logger.warning(
                    "Retaining buffered scan in session %s due to conflict (409): %s",
                    session_id,
                    exc.detail,
                )
                first_reconciliation_error = first_reconciliation_error or exc
                continue
            if len(scans) == 1:
                logger.warning(
                    "Rejecting buffered scan in session %s (%s): %s",
                    session_id,
                    exc.status_code,
                    exc.detail,
                )
                for scan in scans.values():
                    remove_ids.add(id(scan))
                continue
            # Isolate bad/conflicted records so valid scans in the batch persist.
            for uid, scan in scans.items():
                try:
                    await record_marks(
                        db,
                        subject,
                        day,
                        {uid: not scan["isProxy"]},
                        method="socket",
                        scan_audit={uid: audit[uid]},
                    )
                    remove_ids.add(id(scan))
                    saved_count += 1
                except HTTPException as item_exc:
                    if item_exc.status_code == 409:
                        logger.warning(
                            "Retaining buffered scan for student %s in session %s "
                            "due to conflict (409): %s",
                            uid,
                            session_id,
                            item_exc.detail,
                        )
                        first_reconciliation_error = (
                            first_reconciliation_error or item_exc
                        )
                    elif 400 <= item_exc.status_code < 500:
                        logger.warning(
                            "Rejecting buffered scan for student %s in session %s: %s",
                            uid,
                            session_id,
                            item_exc.detail,
                        )
                        remove_ids.add(id(scan))
                    else:
                        first_transient_error = first_transient_error or item_exc
                except Exception as item_exc:
                    first_transient_error = first_transient_error or item_exc
        except Exception as exc:
            first_transient_error = first_transient_error or exc

    if remove_ids:
        buffer[:] = [s for s in buffer if id(s) not in remove_ids]

    if first_reconciliation_error is not None:
        raise first_reconciliation_error
    if first_transient_error is not None:
        raise first_transient_error

    return saved_count


async def flush_attendance_data():
    for session_id in list(active_sessions):
        expected_generation = _session_generations.get(session_id)
        try:
            await _save_buffer(session_id, expected_generation=expected_generation)
        except Exception:
            logger.exception("Failed to flush session %s", session_id)


async def stop_and_save_session(session_id: str, expected_generation=None):
    if expected_generation is None:
        expected_generation = _session_generations.get(session_id)
    async with _acquire_session_lock(session_id):
        if _session_generations.get(session_id) != expected_generation:
            if session_id not in session_locations and expected_generation is not None:
                _prune_close_receipts()
                receipt = _closed_session_receipts.get(
                    (session_id, expected_generation)
                )
                if receipt is not None:
                    return dict(receipt["result"])
            return {
                "ok": False,
                "status": "superseded",
                "message": "Session already closed",
                "details": "Session was replaced by a newer lifecycle.",
                "pending": 0,
            }
        if (
            expected_generation is not None
            and session_id not in session_locations
            and not active_sessions.get(session_id)
        ):
            _prune_close_receipts()
            receipt = _closed_session_receipts.get((session_id, expected_generation))
            if receipt is not None:
                return dict(receipt["result"])
        session_snapshot = dict(session_locations.get(session_id) or {})
        _closing_sessions.add(session_id)
        try:
            saved = await _save_buffer_unlocked(session_id)
        except HTTPException as exc:
            logger.warning(
                "Failed to save session %s (%s): %s",
                session_id,
                exc.status_code,
                exc.detail,
            )
            return {
                "ok": False,
                "status": "reconciliation_pending"
                if exc.status_code == 409
                else "error",
                "message": "Session not saved",
                "details": exc.detail or "Retry pending",
                "status_code": exc.status_code,
                "pending": len(active_sessions.get(session_id, [])),
            }
        except Exception:
            logger.exception("Failed to save session %s", session_id)
            return {
                "ok": False,
                "status": "error",
                "message": "Session not saved",
                "details": "Retry pending",
                "pending": len(active_sessions.get(session_id, [])),
            }
        finally:
            _closing_sessions.discard(session_id)

        remaining_pending = len(active_sessions.get(session_id, []))
        if remaining_pending:
            return {
                "ok": False,
                "status": "error",
                "message": "Session not saved",
                "details": "Pending scans remain",
                "pending": remaining_pending,
            }
        result = {
            "ok": True,
            "status": "closed",
            "message": "Session closed",
            "details": f"Processed {saved} scans.",
            "pending": 0,
        }
        if not active_sessions.get(session_id):
            active_sessions.pop(session_id, None)
            session_locations.pop(session_id, None)
            if expected_generation is not None:
                _prune_close_receipts()
                _closed_session_receipts[(session_id, expected_generation)] = {
                    "sessionId": session_id,
                    "generation": expected_generation,
                    "subjectId": session_snapshot.get("subjectId"),
                    "teacher_id": session_snapshot.get("teacher_id"),
                    "closed_at": time.monotonic(),
                    "result": dict(result),
                }
        return result
