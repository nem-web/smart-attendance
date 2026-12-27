from typing import List, Dict
from app.db.mongo import db
from uuid import uuid4
import pymongo
from bson import BSON
from pymongo.errors import DuplicateKeyError

CANONICAL_DAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
COLLECTION_NAME = "schedules"
LOCK_COLLECTION_NAME = "schedule_locks"


async def ensure_indexes():
    """
    Ensure that we have a unique index on (teacher_id, subject_id).
    This guarantees one schedule document per subject per teacher.
    """
    await db[COLLECTION_NAME].create_index(
        [("teacher_id", pymongo.ASCENDING), ("subject_id", pymongo.ASCENDING)],
        unique=True,
    )


def generate_slot_id():
    return str(uuid4())


def _validate_schedule_documents(documents: List[dict]) -> None:
    """Validate replacement documents before opening a transaction."""
    required_document_fields = {
        "subject_id",
        "teacher_id",
        "subject_name",
        "weekly_schedule",
    }
    required_slot_fields = {
        "slot_id",
        "day",
        "slot",
        "start_time",
        "end_time",
        "room",
        "tracked",
    }

    for document in documents:
        if not isinstance(document, dict):
            raise TypeError("Schedule document must be a mapping")
        if not required_document_fields.issubset(document):
            raise ValueError("Schedule document is missing required fields")
        if not isinstance(document["weekly_schedule"], list):
            raise ValueError("weekly_schedule must be a list")

        for slot in document["weekly_schedule"]:
            if not isinstance(slot, dict) or not required_slot_fields.issubset(slot):
                raise ValueError("Schedule slot is missing required fields")

        # Catch non-BSON-serializable values before mutating the database.
        BSON.encode(document)


def _build_schedule_documents(teacher_id: str, schedule_data: dict) -> List[dict]:
    subjects_map = {}
    timetable = schedule_data.get("timetable", []) or []

    for daily_item in timetable:
        day = daily_item.get("day")
        if not day:
            continue

        periods = daily_item.get("periods", [])
        for p in periods:
            metadata = p.get("metadata", {}) or {}
            subject_id = metadata.get("subject_id")

            if not subject_id:
                continue

            if subject_id not in subjects_map:
                subjects_map[subject_id] = {
                    "subject_id": subject_id,
                    "teacher_id": teacher_id,
                    "subject_name": metadata.get("subject_name"),
                    "weekly_schedule": [],
                }

            slot_entry = {
                "slot_id": generate_slot_id(),
                "day": day,
                "slot": p.get("slot", 0),
                "start_time": p.get("start", ""),
                "end_time": p.get("end", ""),
                "room": metadata.get("room"),
                "tracked": metadata.get("tracked", True),
            }
            subjects_map[subject_id]["weekly_schedule"].append(slot_entry)

    documents = list(subjects_map.values())
    _validate_schedule_documents(documents)
    return documents


async def _ensure_schedule_lock(teacher_id: str) -> None:
    """Ensure the per-teacher lock document exists before starting a transaction."""
    try:
        await db[LOCK_COLLECTION_NAME].update_one(
            {"_id": teacher_id},
            {"$setOnInsert": {"version": 0}},
            upsert=True,
        )
    except DuplicateKeyError:
        # Another concurrent replacement created the lock document first.
        pass


async def save_teacher_schedule(teacher_id: str, schedule_data: dict) -> None:
    """
    Saves a teacher's schedule by converting the blob format
    into Subject-based documents. Replaces existing entries for the teacher
    atomically within a MongoDB transaction.
    """
    documents = _build_schedule_documents(teacher_id, schedule_data)
    await _ensure_schedule_lock(teacher_id)

    async with await db.client.start_session() as session:

        async def replace_teacher_schedule(transaction_session):
            # Touch the per-teacher lock document inside the transaction so
            # concurrent replacements serialize even when the teacher has no
            # existing schedule documents to conflict on.
            lock_result = await db[LOCK_COLLECTION_NAME].update_one(
                {"_id": teacher_id},
                {"$inc": {"version": 1}},
                session=transaction_session,
            )
            if lock_result.matched_count != 1:
                raise RuntimeError("Schedule lock document missing")

            collection = db[COLLECTION_NAME]
            await collection.delete_many(
                {"teacher_id": teacher_id}, session=transaction_session
            )
            if documents:
                await collection.insert_many(documents, session=transaction_session)

        # with_transaction retries transient transaction errors and handles
        # unknown commit results. Non-transient failures abort and propagate.
        await session.with_transaction(replace_teacher_schedule)


async def get_teacher_schedule_blob(teacher_id: str) -> dict:
    """
    Retrieves the schedule for a teacher and reconstructs the blob format
    expected by the frontend (and existing Schema).
    """
    # 1. Fetch all subject-schedules for this teacher
    cursor = db[COLLECTION_NAME].find({"teacher_id": teacher_id})
    subject_docs = await cursor.to_list(length=None)

    # 2. Flatten into the old "Period" list format, grouped by day
    days_map: Dict[str, List[dict]] = {day: [] for day in CANONICAL_DAYS}

    for doc in subject_docs:
        subject_id = doc.get("subject_id")
        subject_name = doc.get("subject_name")
        weekly_schedule = doc.get("weekly_schedule", [])

        for slot in weekly_schedule:
            day = slot.get("day")
            if day in days_map:
                # Reconstruct Period object
                period = {
                    "slot": slot.get("slot", 0),
                    "start": slot.get("start_time"),
                    "end": slot.get("end_time"),
                    "metadata": {
                        "subject_id": subject_id,
                        "subject_name": subject_name,
                        "room": slot.get("room"),
                        "tracked": slot.get("tracked", True),
                        "teacher_id": teacher_id,
                        "slot_id": slot.get("slot_id"),
                    },
                }
                days_map[day].append(period)

    # 3. Sort periods by slot or start time
    timetable = []
    for day_name, periods in days_map.items():
        if periods:
            periods.sort(key=lambda x: x["slot"])
            timetable.append({"day": day_name, "periods": periods})

    # Return full Schedule structure
    return {
        "timetable": timetable,
        "recurring": None,
        "holidays": [],
        "exams": [],
        "meta": {},
    }


async def get_today_schedule_entries(teacher_id: str, day_of_week: str) -> List[dict]:
    """
    Get raw schedule entries for a specific teacher and day.
    """
    cursor = db[COLLECTION_NAME].find(
        {"teacher_id": teacher_id, "weekly_schedule.day": day_of_week}
    )
    subject_docs = await cursor.to_list(length=None)

    flattened_entries = []
    for doc in subject_docs:
        weekly = doc.get("weekly_schedule", [])
        # Filter for the specific day
        day_slots = [s for s in weekly if s.get("day") == day_of_week]

        for s in day_slots:
            entry = {
                "teacher_id": teacher_id,
                "day": s.get("day"),
                "slot": s.get("slot", 0),
                "start_time": s.get("start_time"),
                "end_time": s.get("end_time"),
                "subject_id": doc.get("subject_id"),
                "subject_name": doc.get("subject_name"),
                "room": s.get("room"),
                "tracked": s.get("tracked", True),
                "slot_id": s.get("slot_id"),
            }
            flattened_entries.append(entry)

    # Sort
    flattened_entries.sort(key=lambda x: x.get("slot", 0))
    return flattened_entries


async def get_student_schedule_for_day(
    subject_ids: List[str], day_of_week: str
) -> List[dict]:
    """
    Get schedule entries for a student based on their enrolled subjects and the day.
    """
    if not subject_ids:
        return []

    # Find schedules where subject_id is in the student's list AND day matches
    query = {"subject_id": {"$in": subject_ids}, "weekly_schedule.day": day_of_week}

    cursor = db[COLLECTION_NAME].find(query)
    subject_docs = await cursor.to_list(length=None)

    flattened_entries = []
    for doc in subject_docs:
        weekly = doc.get("weekly_schedule", [])
        day_slots = [s for s in weekly if s.get("day") == day_of_week]

        for s in day_slots:
            entry = {
                "teacher_id": doc.get("teacher_id"),
                "day": s.get("day"),
                "slot": s.get("slot", 0),
                "start_time": s.get("start_time"),
                "end_time": s.get("end_time"),
                "subject_id": doc.get("subject_id"),
                "subject_name": doc.get("subject_name"),
                "room": s.get("room"),
                "tracked": s.get("tracked", True),
                "slot_id": s.get("slot_id"),
            }
            flattened_entries.append(entry)

    flattened_entries.sort(key=lambda x: x.get("start_time", ""))
    return flattened_entries
