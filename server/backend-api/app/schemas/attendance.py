from pydantic import BaseModel, ConfigDict, Field
from datetime import date as Date
from typing import Optional, List


class AttendanceCreate(BaseModel):
    student_id: str
    class_id: str
    date: Date
    period: int
    present: bool
    marked_by: Optional[str]


class AttendanceOut(AttendanceCreate):
    id: str = Field(..., alias="_id")
    created_at: Optional[str]


class AttendanceConfirm(BaseModel):
    subject_id: str
    date: Optional[Date] = None
    present_students: List[str]
    absent_students: List[str]
    preserve_existing_present: bool = False


class QRAttendanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subjectId: str
    date: str
    sessionId: str
    token: str
    latitude: float = Field(..., ge=-90, le=90)
    longitude: float = Field(..., ge=-180, le=180)
    webauthn_credential: Optional[dict] = None
