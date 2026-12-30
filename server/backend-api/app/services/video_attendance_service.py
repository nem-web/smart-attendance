"""Session-scoped video-feed attendance processing service (#644)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable


@dataclass(frozen=True)
class VideoAttendancePolicy:
    """Explicit detection, privacy, and failure policy for video-feed attendance."""

    supported_formats: tuple[str, ...] = ("mp4", "webm")
    max_sampled_frames: int = 30
    confidence_threshold: float = 0.75
    retain_raw_video_by_default: bool = False
    requires_explicit_consent_for_retention: bool = True
    failure_behaviour: str = "fail_closed_never_mark_present"
    detects: str = "session_participant_face_candidates"


DEFAULT_VIDEO_POLICY = VideoAttendancePolicy()


def get_video_attendance_policy() -> dict[str, Any]:
    """Return the serialized video-feed attendance policy."""
    return asdict(DEFAULT_VIDEO_POLICY)


async def _default_ml_frame_matcher(frame: dict[str, Any]) -> dict[str, Any]:
    """Run server-side ML face matching on a sampled video frame."""
    from app.services.ml_client import ml_client

    image_b64 = frame.get("image") or frame.get("frame_b64")
    if not image_b64 or not isinstance(image_b64, str):
        raise ValueError("Frame must include a base64-encoded image")

    candidates = frame.get("candidates") or []
    result = await ml_client.match_faces(image_b64, candidates)
    matches = result.get("matches") or []
    if not matches:
        return {"student_id": None, "confidence": 0.0}
    best = max(matches, key=lambda m: float(m.get("confidence", 0.0)))
    return {
        "student_id": best.get("student_id"),
        "confidence": float(best.get("confidence", 0.0)),
    }


async def process_session_video_frames(
    db: Any,
    *,
    session_id: str,
    actor_id: str,
    actor_role: str,
    frames: list[dict[str, Any]],
    retain_raw_video: bool = False,
    consent_granted: bool = False,
    frame_matcher: Callable[
        [dict[str, Any]], dict[str, Any] | Awaitable[dict[str, Any]]
    ]
    | None = None,
) -> dict[str, Any]:
    """Process sampled video frames for an active attendance session.

    - Scoped to an authorized active session (live socket session or DB session).
    - Raw video is never retained by default; retention is disabled without storage.
    - Any ML/video error fails closed and never silently marks a student present.
    """
    if actor_role not in {"teacher", "admin", "student"}:
        raise PermissionError("Unauthorized role for video attendance processing")

    if retain_raw_video and not consent_granted:
        raise ValueError("Explicit consent is required to retain raw video")
    if retain_raw_video:
        raise ValueError("Raw video retention is not enabled on this server")

    from app.services.attendance_socket_service import (
        active_sessions,
        session_locations,
    )

    live_session = session_locations.get(session_id) or active_sessions.get(session_id)
    session_doc = live_session or await db.qr_sessions.find_one(
        {"sessionId": session_id}
    )
    if not session_doc:
        raise LookupError("Active attendance session not found")

    expires_at = session_doc.get("expiresAt")
    if expires_at is not None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at < datetime.now(timezone.utc):
            raise ValueError("Attendance session has expired")

    if len(frames) > DEFAULT_VIDEO_POLICY.max_sampled_frames:
        raise ValueError(
            f"Too many frames: max {DEFAULT_VIDEO_POLICY.max_sampled_frames} allowed"
        )

    matcher = frame_matcher or _default_ml_frame_matcher
    candidates: list[dict[str, Any]] = []
    errors: list[str] = []

    for idx, frame in enumerate(frames):
        try:
            res = matcher(frame)
            if hasattr(res, "__await__"):
                match = await res
            else:
                match = res
            confidence = float(match.get("confidence", 0.0))
            if (
                match.get("student_id")
                and confidence >= DEFAULT_VIDEO_POLICY.confidence_threshold
            ):
                candidates.append(
                    {
                        "frame_index": idx,
                        "student_id": match["student_id"],
                        "confidence": confidence,
                        "review_status": "pending_review",
                    }
                )
        except Exception as exc:
            # Fail closed: never silently mark a student present on ML/video error
            errors.append(f"frame_{idx}: {exc}")

    return {
        "session_id": session_id,
        "actor_id": actor_id,
        "status": "failed" if errors and not candidates else "processed",
        "raw_video_retained": False,
        "candidates": candidates,
        "marked_present": [],
        "errors": errors,
        "policy": get_video_attendance_policy(),
    }
