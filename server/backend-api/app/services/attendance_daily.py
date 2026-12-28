from collections.abc import Iterable
from datetime import date, datetime, timezone

from bson import ObjectId

from app.db.mongo import db

COLLECTION = "attendance_daily"


async def ensure_indexes():
    """Create unique index to prevent duplicate records for the same subject."""  # noqa: E501
    await db[COLLECTION].create_index(
        [("subjectId", 1)],
        unique=True,
    )

    # Expire documents 7 days after creation
    await db.attendance_logs.create_index(
        "createdAt",
        expireAfterSeconds=604800,  # 7 days in seconds
    )


async def save_daily_summary(
    *,
    subject_id: ObjectId,
    teacher_id: ObjectId | None,
    record_date: str,
    present: int,
    absent: int,
    late: int = 0,
):
    """
    Insert or update a daily attendance summary.

    Refactored to store daily summaries in a map within a single subject document.
    """
    total = present + absent + late
    percentage = round((present / total) * 100, 2) if total > 0 else 0.0

    filter_q = {
        "subjectId": subject_id,
    }

    # We update the specific date in the 'daily' map
    daily_key = f"daily.{record_date}"

    update_doc = {
        "$set": {
            daily_key: {
                "teacherId": teacher_id,
                "present": present,
                "absent": absent,
                "late": late,
                "total": total,
                "percentage": percentage,
            },
            "updatedAt": datetime.now(timezone.utc),
        },
        "$setOnInsert": {
            "subjectId": subject_id,
            "createdAt": datetime.now(timezone.utc),
        },
    }

    await db[COLLECTION].update_one(filter_q, update_doc, upsert=True)


async def get_marked_subject_ids(
    subject_ids: Iterable[str], record_date: str
) -> set[str]:
    """Return the given IDs that already have a daily summary for ``record_date``."""
    # Keep each ID as it was given: "ABC..." and "abc..." are the same ObjectId
    oids = {sid: ObjectId(sid) for sid in subject_ids if ObjectId.is_valid(sid)}
    if not oids:
        return set()

    cursor = db[COLLECTION].find(
        {
            "subjectId": {"$in": list(oids.values())},
            f"daily.{record_date}": {"$exists": True},
        },
        {"subjectId": 1},
    )
    marked = {doc["subjectId"] for doc in await cursor.to_list(length=None)}
    return {sid for sid, oid in oids.items() if oid in marked}


async def save_marked_students(
    subject_id: ObjectId,
    record_date: str,
    present: Iterable[ObjectId] = (),
    absent: Iterable[ObjectId] = (),
):
    """Remember who was marked on a day. ``attendance_logs`` expire, this does not.

    Only IDs are kept. Locations and other scan data stay in the logs.
    """
    lists = {"present": list(present), "absent": list(absent)}
    add = {
        f"marked.{record_date}.{status}": {"$each": ids}
        for status, ids in lists.items()
        if ids
    }
    if not add:
        return

    now = datetime.now(timezone.utc)
    await db[COLLECTION].update_one(
        {"subjectId": subject_id},
        {
            "$addToSet": add,
            "$set": {"updatedAt": now},
            "$setOnInsert": {"createdAt": now},
        },
        upsert=True,
    )


async def apply_date_range(
    subject: dict, start: date | None = None, end: date | None = None
) -> int:
    """Replace the all-time counters in ``subject["students"]`` with the counters
    for the days from ``start`` to ``end``. Both days are included.

    Without dates the all-time counters stay. Returns the number of days in the
    range with attendance, but without a record of who was marked. These days
    are older than this record, and they are not counted.
    """
    if not start and not end:
        return 0

    def in_range(day: str) -> bool:
        # ISO dates sort in date order
        return (not start or day >= start.isoformat()) and (
            not end or day <= end.isoformat()
        )

    doc = await db[COLLECTION].find_one({"subjectId": subject["_id"]}) or {}
    marked = {
        day: (set(ids.get("present", [])), set(ids.get("absent", [])))
        for day, ids in doc.get("marked", {}).items()
        if in_range(day)
    }
    enrolled = {s["student_id"] for s in subject.get("students", [])}

    # Days marked before this record existed can still be in the logs. The logs
    # do not list absent students, so everyone else counts as absent.
    missing = {day for day in doc.get("daily", {}) if in_range(day)} - set(marked)
    if missing:
        logs = db.attendance_logs.find(
            {"subjectId": subject["_id"], "date": {"$in": sorted(missing)}}
        )
        for log in await logs.to_list(length=None):
            present = {
                s["studentId"] for s in log.get("students", []) if not s.get("isProxy")
            }
            marked[log["date"]] = (present, enrolled - present)
            missing.discard(log["date"])

    for student in subject.get("students", []):
        sid = student["student_id"]
        present = sum(sid in ids for ids, _ in marked.values())
        # A teacher can mark a student present after an absent mark
        absent = sum(sid in ids and sid not in p for p, ids in marked.values())
        student["attendance"] = {"present": present, "absent": absent}
    return len(missing)
