import asyncio

import pytest
import pytest_asyncio
from pymongo.errors import OperationFailure

from app.services import schedule_service


@pytest_asyncio.fixture(autouse=True)
async def _transaction_ready_database(db):
    """Require a replica-set database and ensure the schedule indexes exist."""
    hello = await db.command("hello")
    if "setName" not in hello:
        pytest.fail(
            "Schedule atomicity tests require a MongoDB replica set. "
            "See docker-compose.yml for the single-node replica set configuration."
        )
    await schedule_service.ensure_indexes()


def _period(
    subject_id,
    subject_name,
    *,
    slot=1,
    start="09:00",
    end="10:00",
    room="101",
    tracked=True,
):
    return {
        "slot": slot,
        "start": start,
        "end": end,
        "metadata": {
            "subject_id": subject_id,
            "subject_name": subject_name,
            "room": room,
            "tracked": tracked,
        },
    }


def _schedule(*daily_items):
    return {
        "timetable": [{"day": day, "periods": periods} for day, periods in daily_items]
    }


async def _snapshot(db, teacher_id):
    docs = await db.schedules.find({"teacher_id": teacher_id}).to_list(length=None)
    return {doc["subject_id"]: doc for doc in docs}


@pytest.mark.asyncio
async def test_successful_replacement_replaces_existing_schedule(db):
    teacher_id = "teacher-replace"

    await schedule_service.save_teacher_schedule(
        teacher_id,
        _schedule(
            (
                "Monday",
                [_period("subject-old", "Old Subject", slot=1)],
            )
        ),
    )

    replacement = _schedule(
        (
            "Tuesday",
            [
                _period(
                    "subject-new",
                    "New Subject",
                    slot=2,
                    start="10:00",
                    end="11:00",
                    room="202",
                )
            ],
        )
    )
    await schedule_service.save_teacher_schedule(teacher_id, replacement)

    snapshot = await _snapshot(db, teacher_id)
    assert set(snapshot) == {"subject-new"}
    assert snapshot["subject-new"]["subject_name"] == "New Subject"
    assert snapshot["subject-new"]["teacher_id"] == teacher_id
    assert len(snapshot["subject-new"]["weekly_schedule"]) == 1
    assert snapshot["subject-new"]["weekly_schedule"][0]["day"] == "Tuesday"
    assert snapshot["subject-new"]["weekly_schedule"][0]["room"] == "202"

    indexes = await db.schedules.index_information()
    assert "teacher_id_1_subject_id_1" in indexes
    assert indexes["teacher_id_1_subject_id_1"].get("unique") is True


@pytest.mark.asyncio
async def test_insert_failure_preserves_original_schedule(db):
    teacher_id = "teacher-insert-failure"
    original_schedule = _schedule(
        (
            "Monday",
            [
                _period("subject-a", "Subject A", slot=1),
                _period("subject-b", "Subject B", slot=2, room="102"),
            ],
        )
    )
    await schedule_service.save_teacher_schedule(teacher_id, original_schedule)
    before = await _snapshot(db, teacher_id)

    await db.command(
        "collMod",
        "schedules",
        validator={"subject_id": {"$ne": "blocked-subject"}},
    )

    with pytest.raises(OperationFailure):
        await schedule_service.save_teacher_schedule(
            teacher_id,
            _schedule(
                (
                    "Wednesday",
                    [_period("blocked-subject", "Blocked Subject", slot=3)],
                )
            ),
        )

    after = await _snapshot(db, teacher_id)
    assert after == before


@pytest.mark.asyncio
async def test_document_construction_failure_does_not_mutate_database(db):
    teacher_id = "teacher-build-failure"
    original_schedule = _schedule(
        ("Monday", [_period("subject-old", "Old Subject", slot=1)])
    )
    await schedule_service.save_teacher_schedule(teacher_id, original_schedule)
    before = await _snapshot(db, teacher_id)

    malformed_schedule = {
        "timetable": [
            {
                "day": "Monday",
                "periods": [
                    {
                        "slot": 1,
                        "start": "09:00",
                        "end": "10:00",
                        "metadata": ["not", "a", "mapping"],
                    }
                ],
            }
        ]
    }

    with pytest.raises(AttributeError):
        await schedule_service.save_teacher_schedule(teacher_id, malformed_schedule)

    after = await _snapshot(db, teacher_id)
    assert after == before


@pytest.mark.asyncio
async def test_empty_replacement_clears_teacher_schedule(db):
    teacher_id = "teacher-empty-replacement"
    await schedule_service.save_teacher_schedule(
        teacher_id,
        _schedule(
            (
                "Monday",
                [
                    _period("subject-a", "Subject A", slot=1),
                    _period("subject-b", "Subject B", slot=2),
                ],
            )
        ),
    )

    await schedule_service.save_teacher_schedule(teacher_id, {"timetable": []})

    assert await _snapshot(db, teacher_id) == {}


@pytest.mark.asyncio
async def test_replacement_does_not_affect_other_teachers(db):
    teacher_a = "teacher-a"
    teacher_b = "teacher-b"
    shared_subject = "shared-subject"

    await schedule_service.save_teacher_schedule(
        teacher_a,
        _schedule(
            (
                "Monday",
                [
                    _period(
                        shared_subject,
                        "Shared Subject",
                        slot=1,
                        room="A-101",
                    )
                ],
            )
        ),
    )
    await schedule_service.save_teacher_schedule(
        teacher_b,
        _schedule(
            (
                "Monday",
                [
                    _period(
                        shared_subject,
                        "Shared Subject",
                        slot=5,
                        start="14:00",
                        end="15:00",
                        room="B-202",
                    )
                ],
            )
        ),
    )
    teacher_b_before = await _snapshot(db, teacher_b)

    await schedule_service.save_teacher_schedule(
        teacher_a,
        _schedule(
            (
                "Friday",
                [_period("history-subject", "History", slot=2)],
            )
        ),
    )

    teacher_a_after = await _snapshot(db, teacher_a)
    teacher_b_after = await _snapshot(db, teacher_b)

    assert set(teacher_a_after) == {"history-subject"}
    assert teacher_b_after == teacher_b_before
    assert teacher_b_after[shared_subject]["weekly_schedule"][0]["room"] == "B-202"


@pytest.mark.asyncio
async def test_multiple_subjects_and_periods_preserved(db):
    teacher_id = "teacher-multi"
    schedule = _schedule(
        (
            "Monday",
            [
                _period(
                    "math",
                    "Mathematics",
                    slot=1,
                    start="09:00",
                    end="10:00",
                    room="R1",
                    tracked=True,
                ),
                _period(
                    "physics",
                    "Physics",
                    slot=2,
                    start="10:00",
                    end="11:00",
                    room="R2",
                    tracked=False,
                ),
            ],
        ),
        (
            "Wednesday",
            [
                _period(
                    "math",
                    "Mathematics",
                    slot=3,
                    start="11:00",
                    end="12:00",
                    room="R3",
                    tracked=True,
                )
            ],
        ),
        (
            "Friday",
            [
                _period(
                    "physics",
                    "Physics",
                    slot=4,
                    start="14:00",
                    end="15:00",
                    room=None,
                    tracked=True,
                )
            ],
        ),
    )

    await schedule_service.save_teacher_schedule(teacher_id, schedule)

    snapshot = await _snapshot(db, teacher_id)
    assert set(snapshot) == {"math", "physics"}

    math_doc = snapshot["math"]
    assert set(math_doc) == {
        "_id",
        "subject_id",
        "teacher_id",
        "subject_name",
        "weekly_schedule",
    }
    assert math_doc["subject_id"] == "math"
    assert math_doc["teacher_id"] == teacher_id
    assert math_doc["subject_name"] == "Mathematics"
    assert [slot["day"] for slot in math_doc["weekly_schedule"]] == [
        "Monday",
        "Wednesday",
    ]
    assert [
        (slot["slot"], slot["start_time"], slot["end_time"], slot["room"])
        for slot in math_doc["weekly_schedule"]
    ] == [
        (1, "09:00", "10:00", "R1"),
        (3, "11:00", "12:00", "R3"),
    ]

    physics_doc = snapshot["physics"]
    assert physics_doc["subject_name"] == "Physics"
    assert [
        (
            slot["day"],
            slot["slot"],
            slot["start_time"],
            slot["end_time"],
            slot["room"],
            slot["tracked"],
        )
        for slot in physics_doc["weekly_schedule"]
    ] == [
        ("Monday", 2, "10:00", "11:00", "R2", False),
        ("Friday", 4, "14:00", "15:00", None, True),
    ]

    all_slots = math_doc["weekly_schedule"] + physics_doc["weekly_schedule"]
    slot_ids = [slot["slot_id"] for slot in all_slots]
    assert all(isinstance(slot_id, str) and slot_id for slot_id in slot_ids)
    assert len(set(slot_ids)) == len(slot_ids)


@pytest.mark.asyncio
async def test_partial_insert_failure_rolls_back_all_changes(db):
    teacher_id = "teacher-partial-insert"
    original_schedule = _schedule(
        ("Monday", [_period("old-subject", "Old Subject", slot=1)])
    )
    await schedule_service.save_teacher_schedule(teacher_id, original_schedule)
    before = await _snapshot(db, teacher_id)

    await db.command(
        "collMod",
        "schedules",
        validator={"subject_id": {"$ne": "rejected-subject"}},
    )

    replacement = _schedule(
        (
            "Monday",
            [
                _period("accepted-subject", "Accepted Subject", slot=1),
                _period("rejected-subject", "Rejected Subject", slot=2),
            ],
        )
    )

    with pytest.raises(OperationFailure):
        await schedule_service.save_teacher_schedule(teacher_id, replacement)

    after = await _snapshot(db, teacher_id)
    assert after == before
    assert "accepted-subject" not in after
    assert "rejected-subject" not in after


@pytest.mark.asyncio
async def test_concurrent_replacements_for_new_teacher_are_atomic(db):
    teacher_id = "teacher-concurrent-new"
    replacement_count = 8

    def replacement(index):
        return _schedule(
            (
                "Monday",
                [
                    _period(f"subject-a-{index}", f"Subject A {index}", slot=1),
                    _period(f"subject-b-{index}", f"Subject B {index}", slot=2),
                ],
            )
        )

    await asyncio.gather(
        *[
            schedule_service.save_teacher_schedule(teacher_id, replacement(index))
            for index in range(replacement_count)
        ]
    )

    snapshot = await _snapshot(db, teacher_id)
    expected_subject_sets = [
        {f"subject-a-{index}", f"subject-b-{index}"}
        for index in range(replacement_count)
    ]
    assert set(snapshot) in expected_subject_sets
    assert all(doc["teacher_id"] == teacher_id for doc in snapshot.values())
