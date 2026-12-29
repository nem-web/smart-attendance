"""
Holiday management API routes.

Holidays are stored in a dedicated `holidays` collection (per issue #315),
decoupled from the teacher document. Each holiday document looks like:

    {
        "_id": ObjectId,
        "teacher_id": ObjectId,       # owner teacher
        "date": "2026-01-26",         # ISO date string
        "name": "Republic Day"        # display name
    }

Endpoints:
    GET    /schedule/holidays              - Fetch all holidays for the teacher
    POST   /schedule/holidays              - Add a new holiday
    DELETE /schedule/holidays/{holiday_id} - Remove a holiday by its _id
"""

import datetime

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, status
from pymongo.errors import DuplicateKeyError

from app.api.deps import get_current_teacher
from app.db.mongo import db
from app.schemas.holiday import (
    HolidayCalendarConfigRequest,
    HolidayCalendarConfigResponse,
    HolidayCalendarImportRequest,
    HolidayCalendarImportResponse,
    HolidayCalendarPreviewResponse,
    HolidayCreate,
    HolidayListResponse,
    HolidayResponse,
    MessageResponse,
)
from app.services.holiday_calendar_service import (
    PROVIDER_NAME,
    HolidayProviderError,
    build_holiday_preview,
    fetch_public_holidays,
)

router = APIRouter(prefix="/schedule/holidays", tags=["holidays"])


# ─── helpers ─────────────────────────────────────────────────────────


def _doc_to_response(doc: dict) -> HolidayResponse:
    """Convert a MongoDB document to a HolidayResponse."""
    return HolidayResponse(
        id=str(doc["_id"]),
        date=doc["date"],
        name=doc["name"],
        source=doc.get("source") or "manual",
        provider=doc.get("provider"),
        region=doc.get("region"),
        academic_year=doc.get("academic_year"),
    )


# ─── GET /schedule/holidays ─────────────────────────────────────────


@router.get("", response_model=HolidayListResponse)
async def get_holidays(current: dict = Depends(get_current_teacher)):
    """Return all holidays for the authenticated teacher, sorted by date."""
    teacher = current["teacher"]
    teacher_oid = teacher["_id"]

    cursor = db.holidays.find({"teacher_id": teacher_oid}).sort("date", 1)
    holidays = [_doc_to_response(doc) async for doc in cursor]

    return HolidayListResponse(holidays=holidays)


# ─── POST /schedule/holidays ────────────────────────────────────────


@router.post(
    "",
    response_model=HolidayResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_holiday(
    payload: HolidayCreate,
    current: dict = Depends(get_current_teacher),
):
    """Add a holiday. Duplicate dates for the same teacher are rejected (409)."""
    teacher = current["teacher"]
    teacher_oid = teacher["_id"]
    date_str = payload.date.isoformat()

    # Check for duplicate date
    existing = await db.holidays.find_one({"teacher_id": teacher_oid, "date": date_str})
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A holiday already exists on {date_str}",
        )

    doc = {
        "teacher_id": teacher_oid,
        "date": date_str,
        "name": payload.name.strip(),
        "source": "manual",
    }

    try:
        result = await db.holidays.insert_one(doc)
    except DuplicateKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A holiday already exists on {date_str}",
        ) from exc
    doc["_id"] = result.inserted_id

    return _doc_to_response(doc)


# ─── GET /schedule/holidays/calendar-config ─────────────────────────


@router.get("/calendar-config", response_model=HolidayCalendarConfigResponse)
async def get_calendar_config(current: dict = Depends(get_current_teacher)):
    """Return the teacher's saved holiday calendar configuration."""
    teacher_oid = current["teacher"]["_id"]
    config = await db.holiday_calendar_configs.find_one({"teacher_id": teacher_oid})
    if not config:
        return HolidayCalendarConfigResponse(
            country_code="IN",
            region=None,
            academic_year=str(datetime.date.today().year),
            timezone="UTC",
            enabled=False,
            provider=PROVIDER_NAME,
            configured=False,
        )

    return HolidayCalendarConfigResponse(
        country_code=config["country_code"],
        region=config.get("region"),
        academic_year=config["academic_year"],
        timezone=config.get("timezone", "UTC"),
        enabled=bool(config.get("enabled", False)),
        provider=config.get("provider", PROVIDER_NAME),
        configured=True,
    )


# ─── PUT /schedule/holidays/calendar-config ─────────────────────────


@router.put("/calendar-config", response_model=HolidayCalendarConfigResponse)
async def save_calendar_config(
    payload: HolidayCalendarConfigRequest,
    current: dict = Depends(get_current_teacher),
):
    """Save opt-in region, academic year, and timezone settings for holiday imports."""
    teacher_oid = current["teacher"]["_id"]
    doc = {
        "teacher_id": teacher_oid,
        "country_code": payload.country_code,
        "region": payload.region,
        "academic_year": payload.academic_year,
        "timezone": payload.timezone,
        "enabled": payload.enabled,
        "provider": PROVIDER_NAME,
    }
    await db.holiday_calendar_configs.update_one(
        {"teacher_id": teacher_oid},
        {"$set": doc},
        upsert=True,
    )

    return HolidayCalendarConfigResponse(
        country_code=doc["country_code"],
        region=doc["region"],
        academic_year=doc["academic_year"],
        timezone=doc["timezone"],
        enabled=doc["enabled"],
        provider=PROVIDER_NAME,
        configured=True,
    )


# ─── POST /schedule/holidays/calendar-preview ───────────────────────


@router.post("/calendar-preview", response_model=HolidayCalendarPreviewResponse)
async def preview_calendar_holidays(
    payload: HolidayCalendarConfigRequest,
    current: dict = Depends(get_current_teacher),
):
    """Fetch candidate holidays from the provider and preview conflicts without persisting."""
    teacher_oid = current["teacher"]["_id"]

    try:
        candidates = await fetch_public_holidays(
            country_code=payload.country_code,
            academic_year=payload.academic_year,
            region=payload.region,
            tz_name=payload.timezone,
        )
    except HolidayProviderError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc

    existing = await db.holidays.find({"teacher_id": teacher_oid}).to_list(length=None)
    preview = build_holiday_preview(
        candidates,
        existing,
        country_code=payload.country_code,
        region=payload.region,
        academic_year=payload.academic_year,
        tz_name=payload.timezone,
    )
    return HolidayCalendarPreviewResponse(**preview)


# ─── POST /schedule/holidays/calendar-import ────────────────────────


@router.post(
    "/calendar-import",
    response_model=HolidayCalendarImportResponse,
    status_code=status.HTTP_201_CREATED,
)
async def import_calendar_holidays(
    payload: HolidayCalendarImportRequest,
    current: dict = Depends(get_current_teacher),
):
    """Persist reviewed holiday candidates with provenance and deterministic deduplication."""
    teacher_oid = current["teacher"]["_id"]
    effective_region = (payload.region or payload.country_code).upper()

    imported_count = 0
    skipped_count = 0
    overwritten_count = 0
    seen_dates: set[str] = set()
    persisted: list[HolidayResponse] = []

    for item in payload.holidays:
        date_str = item.date.isoformat()
        if date_str in seen_dates:
            skipped_count += 1
            continue
        seen_dates.add(date_str)

        clean_name = item.name.strip()
        if not clean_name:
            skipped_count += 1
            continue

        if item.overwrite:
            match_filter: dict = {"teacher_id": teacher_oid, "date": date_str}
            if item.expected_existing_name is not None:
                match_filter["name"] = item.expected_existing_name

            update_fields = {
                "name": clean_name,
                "source": "imported",
                "provider": payload.provider,
                "region": effective_region,
                "academic_year": payload.academic_year,
            }
            result = await db.holidays.update_one(match_filter, {"$set": update_fields})
            if result.matched_count == 1:
                updated_doc = await db.holidays.find_one(
                    {"teacher_id": teacher_oid, "date": date_str}
                )
                if updated_doc is not None:
                    persisted.append(_doc_to_response(updated_doc))
                overwritten_count += 1
            else:
                # Entry changed or disappeared since preview — do not silently overwrite.
                skipped_count += 1
            continue

        new_doc = {
            "teacher_id": teacher_oid,
            "date": date_str,
            "name": clean_name,
            "source": "imported",
            "provider": payload.provider,
            "region": effective_region,
            "academic_year": payload.academic_year,
        }
        try:
            result = await db.holidays.update_one(
                {"teacher_id": teacher_oid, "date": date_str},
                {"$setOnInsert": new_doc},
                upsert=True,
            )
        except DuplicateKeyError:
            skipped_count += 1
            continue

        if result.upserted_id is not None:
            new_doc["_id"] = result.upserted_id
            persisted.append(_doc_to_response(new_doc))
            imported_count += 1
        else:
            skipped_count += 1

    return HolidayCalendarImportResponse(
        imported_count=imported_count,
        skipped_count=skipped_count,
        overwritten_count=overwritten_count,
        holidays=persisted,
    )


# ─── DELETE /schedule/holidays/:id ──────────────────────────────────


@router.delete("/{holiday_id}", response_model=MessageResponse)
async def delete_holiday(
    holiday_id: str,
    current: dict = Depends(get_current_teacher),
):
    """Remove a holiday by its _id. Only the owning teacher can delete."""
    teacher = current["teacher"]
    teacher_oid = teacher["_id"]

    # Validate ObjectId format
    if not ObjectId.is_valid(holiday_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid holiday ID format",
        )

    result = await db.holidays.delete_one(
        {"_id": ObjectId(holiday_id), "teacher_id": teacher_oid}
    )

    if result.deleted_count == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Holiday not found",
        )

    return MessageResponse(message="Holiday deleted successfully")
