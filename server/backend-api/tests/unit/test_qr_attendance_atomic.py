import asyncio
from unittest.mock import AsyncMock
from pymongo.errors import OperationFailure

import pytest
from bson import ObjectId
from fastapi import HTTPException


from app.services import qr_service


@pytest.mark.asyncio
async def test_concurrent_qr_scans_create_only_one_record(live_qr, db, monkeypatch):
    student_id = str(ObjectId())
    course_id = str(ObjectId())
    collection = db["qr_attendance"]

    await db.subjects.insert_one(
        {
            "_id": ObjectId(course_id),
            "professor_ids": [live_qr.teacher],
            "students": [{"student_id": ObjectId(student_id)}],
        }
    )

    monkeypatch.setattr(qr_service, "db", db)
    monkeypatch.setattr(qr_service, "qr_attendance_col", collection)
    monkeypatch.setattr(
        qr_service,
        "consume_nonce",
        AsyncMock(return_value=True),
    )

    await qr_service.ensure_qr_attendance_indexes()

    both_checked = asyncio.Event()
    checks = 0
    original_find_one = collection.find_one

    async def synchronized_find_one(*args, **kwargs):
        nonlocal checks

        result = await original_find_one(*args, **kwargs)
        checks += 1

        if checks == 2:
            both_checked.set()

        await asyncio.wait_for(both_checked.wait(), timeout=5)
        return result

    monkeypatch.setattr(collection, "find_one", synchronized_find_one)

    token_one = live_qr(course_id)
    token_two = live_qr(course_id)

    assert token_one != token_two

    results = await asyncio.gather(
        qr_service.validate_qr_and_mark(token_one, student_id),
        qr_service.validate_qr_and_mark(token_two, student_id),
        return_exceptions=True,
    )

    successes = [result for result in results if isinstance(result, dict)]
    conflicts = [result for result in results if isinstance(result, HTTPException)]

    assert len(successes) == 1
    assert await db.attendance.count_documents({}) == 1
    assert qr_service.consume_nonce.await_count == 2
    assert len(conflicts) == 1
    assert conflicts[0].status_code == 409
    assert conflicts[0].detail == ("Attendance already marked for this course today")

    assert (
        await collection.count_documents(
            {
                "student_id": student_id,
                "course_id": course_id,
            }
        )
        == 1
    )


@pytest.mark.asyncio
async def test_qr_attendance_rejects_write_when_index_fails(
    live_qr,
    monkeypatch,
):
    course_id = str(ObjectId())
    student_id = str(ObjectId())

    collection = AsyncMock()
    collection.find_one.return_value = None
    collection.create_index.side_effect = OperationFailure("Index creation failed")

    database = AsyncMock()
    database.subjects.find_one.return_value = {
        "_id": ObjectId(course_id),
        "professor_ids": [live_qr.teacher],
        "students": [{"student_id": ObjectId(student_id)}],
    }

    monkeypatch.setattr(qr_service, "db", database)
    monkeypatch.setattr(qr_service, "qr_attendance_col", collection)
    monkeypatch.setattr(
        qr_service,
        "consume_nonce",
        AsyncMock(return_value=True),
    )

    with pytest.raises(HTTPException) as exc:
        await qr_service.validate_qr_and_mark(live_qr(course_id), student_id)

    assert exc.value.status_code == 503
    collection.insert_one.assert_not_called()
    qr_service.consume_nonce.assert_not_awaited()


@pytest.mark.asyncio
async def test_qr_course_id_case_cannot_bypass_duplicate_guard(
    live_qr, db, monkeypatch
):
    student_id = str(ObjectId())
    course_id = str(ObjectId())
    collection = db["qr_attendance"]

    await db.subjects.insert_one(
        {
            "_id": ObjectId(course_id),
            "professor_ids": [live_qr.teacher],
            "students": [{"student_id": ObjectId(student_id)}],
        }
    )

    monkeypatch.setattr(qr_service, "db", db)
    monkeypatch.setattr(qr_service, "qr_attendance_col", collection)
    monkeypatch.setattr(qr_service, "consume_nonce", AsyncMock(return_value=True))

    await qr_service.validate_qr_and_mark(live_qr(course_id), student_id)

    with pytest.raises(HTTPException) as exc:
        await qr_service.validate_qr_and_mark(live_qr(course_id.upper()), student_id)

    assert exc.value.status_code == 409
    assert await collection.count_documents({"student_id": student_id}) == 1
