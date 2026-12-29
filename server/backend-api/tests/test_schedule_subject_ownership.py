from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.schedule import get_current_teacher, router as schedule_router


TEACHER_ID = ObjectId()
SUBJECT_ID = ObjectId()


def _client():
    test_app = FastAPI()
    test_app.include_router(schedule_router)
    test_app.dependency_overrides[get_current_teacher] = lambda: {
        "teacher": {"userId": TEACHER_ID}
    }
    return TestClient(test_app)


def _mock_db(subject):
    schedule_collection = MagicMock()
    schedule_collection.find_one = AsyncMock(return_value=None)
    schedule_collection.insert_one = AsyncMock()
    schedule_collection.update_one = AsyncMock(
        return_value=SimpleNamespace(modified_count=1)
    )

    subjects_collection = MagicMock()
    subjects_collection.find_one = AsyncMock(return_value=subject)

    database = MagicMock()
    database.__getitem__.return_value = schedule_collection
    database.subjects = subjects_collection
    return database, schedule_collection, subjects_collection


def _payload():
    return {
        "subject_id": str(SUBJECT_ID),
        "day": "Monday",
        "start_time": "09:00",
        "end_time": "10:00",
    }


def test_add_schedule_slot_accepts_teacher_owned_subject():
    subject = {
        "_id": SUBJECT_ID,
        "name": "Mathematics",
        "professor_ids": [TEACHER_ID],
    }
    database, schedules, subjects = _mock_db(subject)

    with patch("app.api.routes.schedule.db", database), _client() as client:
        response = client.post("/schedule", json=_payload())

    assert response.status_code == 201
    subjects.find_one.assert_awaited_once_with({"_id": SUBJECT_ID})
    schedules.insert_one.assert_awaited_once_with(
        {
            "subject_id": str(SUBJECT_ID),
            "teacher_id": str(TEACHER_ID),
            "subject_name": "Mathematics",
            "weekly_schedule": [],
        }
    )
    schedules.update_one.assert_awaited_once()


def test_add_schedule_slot_rejects_another_teachers_subject():
    subject = {
        "_id": SUBJECT_ID,
        "name": "Mathematics",
        "professor_ids": [ObjectId()],
    }
    database, schedules, subjects = _mock_db(subject)

    with patch("app.api.routes.schedule.db", database), _client() as client:
        response = client.post("/schedule", json=_payload())

    assert response.status_code == 403
    schedules.find_one.assert_not_awaited()
    schedules.insert_one.assert_not_awaited()
    schedules.update_one.assert_not_awaited()
    subjects.find_one.assert_awaited_once_with({"_id": SUBJECT_ID})


def test_add_schedule_slot_rejects_unknown_subject():
    database, schedules, subjects = _mock_db(None)

    with patch("app.api.routes.schedule.db", database), _client() as client:
        response = client.post("/schedule", json=_payload())

    assert response.status_code == 404
    schedules.find_one.assert_not_awaited()
    schedules.insert_one.assert_not_awaited()
    schedules.update_one.assert_not_awaited()
    subjects.find_one.assert_awaited_once_with({"_id": SUBJECT_ID})
