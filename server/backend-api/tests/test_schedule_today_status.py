"""GET /schedule/today must say whether attendance was taken for each class."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import mongomock
import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.schedule import get_current_teacher
from app.api.routes.schedule import router as schedule_router

MATHS = str(ObjectId())
PHYSICS = str(ObjectId())

# 20:00 UTC on Sunday is already 01:30 on Monday in the school's time zone.
NOW_UTC = datetime(2026, 1, 4, 20, 0, tzinfo=timezone.utc)
SCHOOL_DATE = "2026-01-05"
UTC_DATE = "2026-01-04"


class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW_UTC.astimezone(tz)


class AsyncCursor:
    def __init__(self, cursor):
        self._cursor = cursor

    async def to_list(self, length=None):
        return list(self._cursor)


class AsyncCollection:
    """The part of Motor's API the lookup uses, on top of mongomock."""

    def __init__(self, collection):
        self.sync = collection
        self.find_calls = 0

    def find(self, *args, **kwargs):
        self.find_calls += 1
        return AsyncCursor(self.sync.find(*args, **kwargs))


@pytest.fixture
def attendance():
    collection = AsyncCollection(mongomock.MongoClient().test.attendance_daily)
    with patch("app.services.attendance_daily.db", {"attendance_daily": collection}):
        yield collection


@pytest.fixture
def get_today(monkeypatch, attendance):
    monkeypatch.setenv("SCHOOL_TIMEZONE", "Asia/Kolkata")
    app = FastAPI()
    app.include_router(schedule_router)
    app.dependency_overrides[get_current_teacher] = lambda: {
        "teacher": {"userId": "teacher-123"}
    }

    def _get_today(*entries):
        lookup = AsyncMock(return_value=list(entries))
        with (
            patch("app.api.routes.schedule.datetime", FrozenDatetime),
            patch("app.services.schedule_service.get_today_schedule_entries", lookup),
            TestClient(app) as client,
        ):
            response = client.get("/schedule/today")
        assert response.status_code == 200
        lookup.assert_awaited_once_with("teacher-123", "Monday")
        return [c["attendance_status"] for c in response.json()["classes"]]

    return _get_today


def entry(subject_id=MATHS, slot=1, **extra):
    return {
        "subject_id": subject_id,
        "subject_name": "Class",
        "start_time": "09:00",
        "end_time": "10:00",
        "slot": slot,
        "tracked": True,
        **extra,
    }


def mark(attendance, subject_id, *dates):
    summary = {"present": 0, "absent": 3, "late": 0, "total": 3, "percentage": 0.0}
    attendance.sync.insert_one(
        {"subjectId": ObjectId(subject_id), "daily": {d: summary for d in dates}}
    )


def test_completed_when_attendance_was_saved_today(get_today, attendance):
    mark(attendance, MATHS, SCHOOL_DATE)
    assert get_today(entry()) == ["completed"]


def test_pending_when_the_subject_has_no_attendance(get_today):
    assert get_today(entry()) == ["pending"]


def test_attendance_from_another_date_does_not_count(get_today, attendance):
    mark(attendance, MATHS, "2025-12-29", UTC_DATE)
    assert get_today(entry()) == ["pending"]


def test_each_subject_gets_its_own_status_from_one_query(get_today, attendance):
    mark(attendance, PHYSICS, SCHOOL_DATE)
    statuses = get_today(entry(MATHS, 1), entry(PHYSICS, 2), entry(MATHS, 3))
    assert statuses == ["pending", "completed", "pending"]
    assert attendance.find_calls == 1


@pytest.mark.parametrize("not_applicable", [{"tracked": False}, {"subject_id": None}])
def test_null_when_the_class_takes_no_attendance(get_today, attendance, not_applicable):
    mark(attendance, MATHS, SCHOOL_DATE)
    assert get_today(entry(**{"subject_id": MATHS, **not_applicable})) == [None]


def test_a_subject_id_that_is_not_an_object_id_is_pending(get_today):
    assert get_today(entry("legacy-id")) == ["pending"]


def test_a_subject_id_stored_in_upper_case_still_matches(get_today, attendance):
    subject_id = "abcdef0123456789abcdef01"
    mark(attendance, subject_id, SCHOOL_DATE)
    assert get_today(entry(subject_id.upper())) == ["completed"]


def test_no_classes_today(get_today, attendance):
    assert get_today() == []
    assert attendance.find_calls == 0
