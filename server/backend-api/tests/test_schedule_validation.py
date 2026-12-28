import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.schedule import router as schedule_router, get_current_teacher


@pytest.fixture
def client():
    test_app = FastAPI()
    test_app.include_router(schedule_router)

    def override_get_current_teacher():
        return {"teacher": {"userId": "teacher-123"}}

    test_app.dependency_overrides[get_current_teacher] = override_get_current_teacher
    with TestClient(test_app) as test_client:
        yield test_client
    test_app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "payload",
    [
        {
            "subject_id": "sub1",
            "day": "Funday",
            "start_time": "09:00",
            "end_time": "10:00",
        },
        {
            "subject_id": "sub1",
            "day": "Monday",
            "start_time": "9am",
            "end_time": "10:00",
        },
        {
            "subject_id": "sub1",
            "day": "Monday",
            "start_time": "25:00",
            "end_time": "10:00",
        },
        {
            "subject_id": "sub1",
            "day": "Monday",
            "start_time": "09:00",
            "end_time": "10:60",
        },
        {
            "subject_id": "sub1",
            "day": "Monday",
            "start_time": "10:00",
            "end_time": "09:00",
        },
        {
            "subject_id": "sub1",
            "day": "Monday",
            "start_time": "09:0\u0660",
            "end_time": "10:00",
        },
        {
            "subject_id": "sub1",
            "day": "Monday",
            "start_time": "09:00\n",
            "end_time": "10:00",
        },
        {
            "subject_id": "sub1",
            "day": "Monday",
            "start_time": "10:00",
            "end_time": "10:00",
        },
    ],
)
def test_add_schedule_slot_rejects_invalid_day_or_time(client, payload):
    response = client.post("/schedule", json=payload)
    assert response.status_code == 422
