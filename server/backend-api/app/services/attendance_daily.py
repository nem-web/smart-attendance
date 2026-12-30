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

    await db.attendance.create_index([("subject_id", 1), ("period", 1), ("date", 1)])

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
    session=None,
    database=None,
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

    target = db if database is None else database
    await target[COLLECTION].update_one(
        filter_q, update_doc, upsert=True, session=session
    )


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


def _normalize_date(value: date | str | None) -> date | None:
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(value)


async def apply_date_range(
    subject: dict,
    start: date | str | None = None,
    end: date | str | None = None,
    database=None,
) -> int:
    """Replace the all-time counters in ``subject["students"]`` with the counters
    for the days from ``start`` to ``end`` (both inclusive).

    Source priority per (student, day):
      1. Canonical ``db.attendance`` records with ``period == 0``.
      2. Legacy ``attendance_daily.marked`` arrays (excluding contradictory entries).
      3. Unexpired ``attendance_logs`` for remaining uncovered days.

    Returns the number of days in ``attendance_daily.daily`` within the range
    that have no student-level records in any source.
    """
    start_d = _normalize_date(start)
    end_d = _normalize_date(end)
    if not start_d and not end_d:
        return 0

    def in_range(day: str) -> bool:
        return (not start_d or day >= start_d.isoformat()) and (
            not end_d or day <= end_d.isoformat()
        )

    target_db = db if database is None else database
    bounds = {}
    if start_d:
        bounds["$gte"] = start_d.isoformat()
    if end_d:
        bounds["$lte"] = end_d.isoformat()

    canonical: dict[tuple, bool] = {}
    canonical_days: set[str] = set()
    cursor = target_db.attendance.find(
        {"subject_id": subject["_id"], "period": 0, "date": bounds},
        {"student_id": 1, "date": 1, "present": 1},
    )
    async for row in cursor:
        sid = row.get("student_id")
        day = row.get("date")
        if sid is not None and day:
            canonical[(sid, day)] = bool(row.get("present"))
            canonical_days.add(day)

    doc = await target_db.attendance_daily.find_one({"subjectId": subject["_id"]}) or {}
    resolved: dict[tuple, bool] = {}
    marked_days: set[str] = set()

    # 2. Legacy attendance_daily.marked (explicit present/absent arrays per student/day)
    for day, ids in doc.get("marked", {}).items():
        if not in_range(day):
            continue
        p_set = set(ids.get("present", []))
        a_set = set(ids.get("absent", []))
        both = p_set & a_set
        for sid in p_set - both:
            resolved[(sid, day)] = True
        for sid in a_set - both:
            resolved[(sid, day)] = False
        marked_days.add(day)

    # 3. Unexpired attendance_logs for any remaining missing (student, day) entries.
    # Resolve the latest audit event per (student, day) before applying source
    # precedence. Never infer absent status solely because a student is missing from
    # a partial log.
    log_days: set[str] = set()
    log_latest: dict[tuple, tuple[str, int, bool]] = {}
    seq = 0
    logs = target_db.attendance_logs.find({"subjectId": subject["_id"], "date": bounds})
    for log in await logs.to_list(length=None):
        day = log.get("date")
        if not day or not in_range(day):
            continue
        log_days.add(day)
        log_ts = str(log.get("updatedAt") or log.get("createdAt") or "")
        for scan in log.get("students", []):
            seq += 1
            sid = scan.get("studentId")
            if sid is None:
                continue
            scan_ts = str(scan.get("scanTime") or log_ts)
            is_present = not (bool(scan.get("isProxy")) or scan.get("present") is False)
            key = (sid, day)
            prev = log_latest.get(key)
            if prev is None or (scan_ts, seq) > (prev[0], prev[1]):
                log_latest[key] = (scan_ts, seq, is_present)

    for key, (_, _, is_present) in log_latest.items():
        if key not in resolved and key not in canonical:
            resolved[key] = is_present

    # Canonical records always take precedence per (student, day).
    resolved.update(canonical)

    covered_days = canonical_days | marked_days | log_days
    missing = {day for day in doc.get("daily", {}) if in_range(day)} - covered_days

    for student in subject.get("students", []):
        sid = student["student_id"]
        present = sum(
            1
            for (s_id, _), is_present in resolved.items()
            if s_id == sid and is_present
        )
        absent = sum(
            1
            for (s_id, _), is_present in resolved.items()
            if s_id == sid and not is_present
        )
        student["attendance"] = {"present": present, "absent": absent}
    return len(missing)
