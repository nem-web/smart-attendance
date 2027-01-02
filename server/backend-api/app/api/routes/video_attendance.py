"""Session-scoped video attendance API routes (#645)."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from app.api.deps import get_current_teacher
from app.core.config import (
    RATE_LIMIT_ATTENDANCE_MARK,
    RATE_LIMIT_VIDEO_PROCESS,
    VIDEO_MAX_TOTAL_BYTES,
)
from app.core.limiter import get_teacher_rate_limit_key, limiter
from app.db.mongo import db
from app.schemas.video_attendance import (
    VideoFramesProcessRequest,
    VideoFramesProcessResponse,
    VideoSessionCreateRequest,
    VideoSessionResponse,
)
from app.services.video_attendance import (
    close_video_session,
    create_video_session,
    process_video_frames,
)

router = APIRouter(tags=["Video Attendance"])

_MAX_CONTENT_LENGTH_BYTES = VIDEO_MAX_TOTAL_BYTES * 2


async def _enforce_video_content_length(request: Request) -> None:
    content_length = request.headers.get("content-length")
    if content_length is None:
        return
    try:
        parsed_length = int(content_length)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid Content-Length header")
    if parsed_length > _MAX_CONTENT_LENGTH_BYTES:
        raise HTTPException(
            status_code=413,
            detail="Request payload exceeds maximum allowed size",
        )


@router.post(
    "/sessions",
    response_model=VideoSessionResponse,
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit(
    RATE_LIMIT_ATTENDANCE_MARK,
    key_func=get_teacher_rate_limit_key,
    override_defaults=True,
)
async def create_session_route(
    request: Request,
    response: Response,
    payload: VideoSessionCreateRequest,
    current_teacher: dict = Depends(get_current_teacher),
) -> VideoSessionResponse:
    """Create an active server-side video attendance session for a subject."""
    return await create_video_session(
        db,
        teacher_id=current_teacher["id"],
        subject_id=payload.subject_id,
        ttl_minutes=payload.ttl_minutes,
    )


@router.post(
    "/sessions/{session_id}/close",
    response_model=VideoSessionResponse,
)
async def close_session_route(
    session_id: str,
    current_teacher: dict = Depends(get_current_teacher),
) -> VideoSessionResponse:
    """Close an active video attendance session owned by the teacher."""
    return await close_video_session(
        db,
        teacher_id=current_teacher["id"],
        session_id=session_id,
    )


@router.post(
    "/sessions/{session_id}/video-frames",
    response_model=VideoFramesProcessResponse,
    dependencies=[Depends(_enforce_video_content_length)],
)
@limiter.limit(
    RATE_LIMIT_VIDEO_PROCESS,
    key_func=get_teacher_rate_limit_key,
    override_defaults=True,
)
async def process_video_frames_route(
    session_id: str,
    request: Request,
    response: Response,
    payload: VideoFramesProcessRequest,
    current_teacher: dict = Depends(get_current_teacher),
) -> VideoFramesProcessResponse:
    """Process bounded JPEG/PNG frames for an active session without writing marks."""
    return await process_video_frames(
        db,
        teacher_id=current_teacher["id"],
        session_id=session_id,
        payload=payload,
    )
