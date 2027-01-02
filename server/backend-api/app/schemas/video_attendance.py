"""Pydantic v2 request and response schemas for session-scoped video processing."""

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import (
    VIDEO_MAX_DURATION_MS,
    VIDEO_MAX_FRAMES_PER_REQUEST,
)


class VideoSessionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_id: str = Field(..., min_length=1, max_length=64)
    ttl_minutes: Optional[int] = Field(default=None, ge=5, le=240)


class VideoProcessingLimits(BaseModel):
    max_frames_per_request: int
    max_frame_bytes: int
    max_total_bytes: int
    max_duration_ms: int
    processing_timeout_seconds: float
    allowed_mime_types: List[str]
    recommended_sample_fps: float = 1.5


class VideoSessionResponse(BaseModel):
    session_id: str
    subject_id: str
    status: Literal["active", "closed"]
    created_at: datetime
    expires_at: datetime
    closed_at: Optional[datetime] = None
    limits: VideoProcessingLimits


class VideoFrameInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    image_base64: str = Field(..., min_length=1)
    captured_at_ms: Optional[int] = Field(default=None, ge=0)
    frame_index: Optional[int] = Field(default=None, ge=0)


class VideoFramesProcessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_id: str = Field(..., min_length=1, max_length=64)
    frames: List[VideoFrameInput] = Field(
        ...,
        min_length=1,
        max_length=VIDEO_MAX_FRAMES_PER_REQUEST,
    )
    duration_ms: int = Field(..., ge=0, le=VIDEO_MAX_DURATION_MS)


class StudentVideoResult(BaseModel):
    student_id: str
    name: str
    roll: str
    outcome: Literal[
        "verified",
        "low_confidence",
        "mismatch",
        "liveness_failed",
        "not_seen",
    ]
    confidence: Optional[float] = None
    distance: Optional[float] = None
    liveness_passed: Optional[bool] = None
    frames_seen: int
    review_required: bool


class FrameProcessingStatus(BaseModel):
    frame_index: int
    status: Literal["ok", "invalid_media", "timeout", "ml_unavailable"]
    faces_detected: int = 0
    liveness_failed_count: int = 0
    mismatch_count: int = 0
    error_class: Optional[str] = None


class VideoBatchSummary(BaseModel):
    enrolled_count: int
    verified_count: int
    low_confidence_count: int
    mismatch_count: int
    liveness_failed_count: int
    not_seen_count: int
    unmatched_faces_count: int
    review_required: bool


class VideoFramesProcessResponse(BaseModel):
    session_id: str
    subject_id: str
    technical_status: Literal["ok", "partial", "timeout", "ml_unavailable"]
    error_class: Optional[str] = None
    attendance_written: Literal[False] = False
    frames_submitted: int
    frames_processed: int
    frames_failed: int
    processing_time_ms: float
    student_results: List[StudentVideoResult]
    frame_results: List[FrameProcessingStatus]
    summary: VideoBatchSummary
