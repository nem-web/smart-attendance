"""
Pydantic schemas for the Dynamic QR Code attendance system.

Separate schemas keep validation rules co-located and let FastAPI
auto-generate OpenAPI docs for the new endpoints.
"""

from pydantic import BaseModel, ConfigDict, Field
from typing import Literal, Optional


# ── Request Bodies ──────────────────────────────────────────────


class LocationPayload(BaseModel):
    """Geo-location sent by the student's device."""

    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)


class QRMarkAttendanceRequest(BaseModel):
    """Student scans a QR and submits this body to mark attendance."""

    model_config = ConfigDict(extra="forbid")
    qr_token: str = Field(min_length=1, max_length=4096)
    # Accept an older client's ID only as an assertion, never as authority.
    student_id: Optional[str] = None
    location: LocationPayload
    webauthn_credential: Optional[dict] = None


# ── Response Bodies ─────────────────────────────────────────────


class QRGenerateResponse(BaseModel):
    """Returned to the teacher after QR generation."""

    qr_token: str = Field(
        ...,
        description="Signed JWT to be encoded into a QR image",
    )
    expires_in_seconds: float = Field(
        gt=0,
        description="Client-side hint: how long the QR is valid",
    )


class QRMarkAttendanceResponse(BaseModel):
    """Returned on successful attendance marking."""

    proxy_suspected: bool
    distance: float
    success: bool = True
    message: str = "Attendance marked successfully"
    attendance_id: str = Field(
        ...,
        description="Database ID of the new attendance record",
    )
    course_id: str
    student_id: str
    method: Literal["qr", "qr_fallback"] = "qr"
    fallback_reason: Optional[str] = Field(
        default=None,
        description="Technical failure that opened the QR fallback, if it was used",
    )


class QRErrorResponse(BaseModel):
    """Generic error envelope (used in OpenAPI examples only)."""

    detail: str
