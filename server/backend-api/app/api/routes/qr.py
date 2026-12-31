"""Issue classroom QR tokens and accept authenticated, device-bound scans."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.api.deps import get_current_teacher
from app.api.routes.attendance import verify_qr_device
from app.core.config import RATE_LIMIT_ATTENDANCE_MARK
from app.core.limiter import limiter
from app.core.security import get_current_user
from app.schemas.qr import (
    QRGenerateResponse,
    QRMarkAttendanceRequest,
    QRMarkAttendanceResponse,
)
from app.services.qr_service import generate_qr_for_course, validate_qr_and_mark

qr_router = APIRouter(prefix="/qr", tags=["QR Code"])
qr_attendance_router = APIRouter(prefix="/attendance", tags=["QR Attendance"])


@qr_router.get("/generate", response_model=QRGenerateResponse)
async def generate_qr(
    course_id: str,
    session_id: str,
    generation: str,
    response: Response,
    teacher=Depends(get_current_teacher),
):
    response.headers["Cache-Control"] = "no-store"
    return await generate_qr_for_course(
        course_id, str(teacher["id"]), session_id, generation
    )


@qr_attendance_router.post("/qr-mark", response_model=QRMarkAttendanceResponse)
@limiter.limit(RATE_LIMIT_ATTENDANCE_MARK)
async def qr_mark_attendance(
    body: QRMarkAttendanceRequest,
    request: Request,
    response: Response,
    current_user=Depends(get_current_user),
):
    student_id = current_user["id"]
    if current_user["role"] != "student" or (
        body.student_id is not None and body.student_id != student_id
    ):
        raise HTTPException(403, "You can only mark attendance for yourself")

    await verify_qr_device(current_user, body.webauthn_credential, request)
    record = await validate_qr_and_mark(
        body.qr_token, student_id, location=body.location.model_dump()
    )
    return QRMarkAttendanceResponse(
        attendance_id=record["_id"],
        course_id=record["course_id"],
        student_id=record["student_id"],
        proxy_suspected=record["proxy_suspected"],
        distance=record["distance"],
        method=record.get("method", "qr"),
        fallback_reason=(record.get("fallback") or {}).get("reason"),
    )
