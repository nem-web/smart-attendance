from collections.abc import Iterable
from datetime import datetime, timezone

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
