"""Bulk import preview & confirm routes for timetable, holidays, and exam days."""

from __future__ import annotations

from datetime import datetime
from typing import Any, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from pydantic import BaseModel

from app.api.deps import get_current_teacher
from app.db.mongo import db
from app.db.subjects_repo import get_subjects_by_ids
from app.services.calendar_import_service import (
    MAX_FILE_BYTES,
    MAX_ROWS,
    ImportValidationError,
    build_preview,
    extract_rows,
)

router = APIRouter(prefix="/schedule/import", tags=["schedule-import"])


class TimetableImportItem(BaseModel):
    day: str
    start_time: str
    end_time: str
    subject: Optional[str] = None
    subject_id: Optional[str] = None
    room: Optional[str] = None


class DateImportItem(BaseModel):
    date: str
    name: str


class ConfirmImportRequest(BaseModel):
    timetable: List[TimetableImportItem] = []
    holidays: List[DateImportItem] = []
    exams: List[DateImportItem] = []


async def _existing_dates(teacher_oid: Any) -> tuple[set[str], set[str]]:
    holiday_docs = await db.holidays.find(
        {"teacher_id": teacher_oid}, {"date": 1, "_id": 0}
    ).to_list(length=None)
    exam_docs = await db.exams.find(
        {"teacher_id": teacher_oid}, {"date": 1, "_id": 0}
    ).to_list(length=None)
    return (
        {d["date"] for d in holiday_docs if "date" in d},
        {d["date"] for d in exam_docs if "date" in d},
    )


async def _existing_slots(teacher_id: str) -> list[dict[str, Any]]:
    docs = (
        await db["schedules"]
        .find({"teacher_id": teacher_id}, {"weekly_schedule": 1, "_id": 0})
        .to_list(length=None)
    )
    slots: list[dict[str, Any]] = []
    for doc in docs:
        for s in doc.get("weekly_schedule", []) or []:
            if s.get("day") and s.get("start_time") and s.get("end_time"):
                slots.append(s)
    return slots


@router.post("/preview")
async def preview_calendar_import(
    file: UploadFile = File(...),
    current: dict = Depends(get_current_teacher),
):
    """Parse and validate a CSV/XLSX/PDF without writing anything to MongoDB."""
    teacher = current.get("teacher")
    if not teacher:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Teacher profile not found",
        )

    content = await file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "File exceeds maximum allowed size of "
                f"{MAX_FILE_BYTES // (1024 * 1024)} MB."
            ),
        )
    try:
        rows = extract_rows(file.filename or "", content)
    except ImportValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    existing_holidays, existing_exams = await _existing_dates(teacher.get("_id"))
    existing_slots = await _existing_slots(str(teacher.get("userId")))
    return build_preview(
        rows,
        existing_holidays=existing_holidays,
        existing_exams=existing_exams,
        existing_slots=existing_slots,
    )


@router.post("/confirm", status_code=status.HTTP_201_CREATED)
async def confirm_calendar_import(
    payload: ConfirmImportRequest,
    current: dict = Depends(get_current_teacher),
):
    """Validate and persist confirmed timetable, holiday, and exam-day records.

    Changes are rolled back on failure.
    """
    teacher = current.get("teacher")
    if not teacher:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Teacher profile not found",
        )

    total_rows = len(payload.timetable) + len(payload.holidays) + len(payload.exams)
    if total_rows > MAX_ROWS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Import exceeds maximum limit of {MAX_ROWS} rows.",
        )

    teacher_oid = teacher.get("_id")
    teacher_id = str(teacher.get("userId"))

    raw_rows: list[dict[str, str]] = []
    for item in payload.timetable:
        raw_rows.append(
            {
                "type": "timetable",
                "day": item.day,
                "start_time": item.start_time,
                "end_time": item.end_time,
                "subject": item.subject or "",
                "subject_id": item.subject_id or "",
                "room": item.room or "",
            }
        )
    for item in payload.holidays:
        raw_rows.append({"type": "holiday", "date": item.date, "name": item.name})
    for item in payload.exams:
        raw_rows.append({"type": "exam", "date": item.date, "name": item.name})

    existing_holidays, existing_exams = await _existing_dates(teacher_oid)
    existing_slots = await _existing_slots(teacher_id)
    preview = build_preview(
        raw_rows,
        existing_holidays=existing_holidays,
        existing_exams=existing_exams,
        existing_slots=existing_slots,
    )
    if not preview["summary"]["can_confirm"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": "Import validation failed.",
                "errors": preview["errors"],
            },
        )

    inserted_holiday_ids: list[Any] = []
    inserted_exam_ids: list[Any] = []
    pushed_slots: list[tuple[str, str]] = []
    created_schedule_ids: list[Any] = []

    try:
        now = datetime.utcnow()

        for h in preview["holidays"]:
            doc = {"teacher_id": teacher_oid, "date": h["date"], "name": h["name"]}
            res = await db.holidays.insert_one(doc)
            inserted_holiday_ids.append(res.inserted_id)

        for e in preview["exams"]:
            doc = {
                "teacher_id": teacher_oid,
                "date": e["date"],
                "name": e["name"],
                "createdAt": now,
                "updatedAt": now,
            }
            res = await db.exams.insert_one(doc)
            inserted_exam_ids.append(res.inserted_id)

        for slot_item in preview["timetable"]:
            subject_id = slot_item.get("subject_id")
            if not subject_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        "Each timetable slot must include a valid subject_id "
                        "before confirming."
                    ),
                )

            schedule_doc = await db["schedules"].find_one(
                {"subject_id": subject_id, "teacher_id": teacher_id}
            )
            if not schedule_doc:
                subjects = await get_subjects_by_ids([subject_id])
                if not subjects:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Subject not found: {subject_id}",
                    )
                new_doc = {
                    "subject_id": subject_id,
                    "teacher_id": teacher_id,
                    "subject_name": subjects[0].get("name") or slot_item.get("subject"),
                    "weekly_schedule": [],
                }
                res = await db["schedules"].insert_one(new_doc)
                created_schedule_ids.append(res.inserted_id)

            new_slot = {
                "slot_id": str(uuid4()),
                "day": slot_item["day"],
                "slot": 0,
                "start_time": slot_item["start_time"],
                "end_time": slot_item["end_time"],
                "room": slot_item.get("room"),
                "tracked": True,
            }
            await db["schedules"].update_one(
                {"subject_id": subject_id, "teacher_id": teacher_id},
                {"$push": {"weekly_schedule": new_slot}},
            )
            pushed_slots.append((subject_id, new_slot["slot_id"]))

    except Exception:
        if inserted_holiday_ids:
            await db.holidays.delete_many({"_id": {"$in": inserted_holiday_ids}})
        if inserted_exam_ids:
            await db.exams.delete_many({"_id": {"$in": inserted_exam_ids}})
        for subject_id, slot_id in pushed_slots:
            await db["schedules"].update_one(
                {"subject_id": subject_id, "teacher_id": teacher_id},
                {"$pull": {"weekly_schedule": {"slot_id": slot_id}}},
            )
        if created_schedule_ids:
            await db["schedules"].delete_many({"_id": {"$in": created_schedule_ids}})
        raise

    return {
        "status": "success",
        "imported": {
            "timetable": len(pushed_slots),
            "holidays": len(inserted_holiday_ids),
            "exams": len(inserted_exam_ids),
        },
    }
