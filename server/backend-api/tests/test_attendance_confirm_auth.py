"""Only a teacher of the subject may confirm attendance, for enrolled students."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import attendance
from app.utils.jwt_token import create_jwt

SUBJECT = ObjectId()
OTHER_TEACHER = ObjectId()
TEACHER = ObjectId()
ENROLLED = ObjectId()
ENROLLED_TOO = ObjectId()
STRANGER = ObjectId()
DATE = "2026-01-05"


def headers(user_id, role="teacher"):
    return {"Authorization": f"Bearer {create_jwt(str(user_id), role)}"}


@pytest.fixture
def db():
    db = MagicMock()
    db.users.find_one = AsyncMock(side_effect=lambda query: {"_id": query["_id"]})
    db.teachers.find_one = AsyncMock(return_value={"name": "Teacher"})
    db.subjects.find_one = AsyncMock(
        return_value={
            "_id": SUBJECT,
            # TEACHER is not first: the acting teacher must be recorded, not [0]
            "professor_ids": [OTHER_TEACHER, TEACHER],
            "students": [{"student_id": ENROLLED}, {"student_id": ENROLLED_TOO}],
        }
    )
    db.subjects.update_one = AsyncMock()
    db.subjects.bulk_write = AsyncMock()
    db.attendance_logs.find_one = AsyncMock(return_value=None)
    return db


@pytest.fixture
def writes(db):
    """The writers that keep a history of confirmed attendance."""
    return MagicMock(
        log=AsyncMock(return_value=None), summary=AsyncMock(), marked=AsyncMock()
    )


@pytest.fixture
def confirm(db, writes):
    app = FastAPI()
    app.include_router(attendance.router)

    def _confirm(headers=None, present=(), absent=()):
        return client.post(
            "/attendance/confirm",
            headers=headers,
            json={
                "subject_id": str(SUBJECT),
                "date": DATE,
                "present_students": [str(s) for s in present],
                "absent_students": [str(s) for s in absent],
            },
        )

    with (
        patch("app.api.deps.db", db),
        patch.object(attendance, "db", db),
        patch.object(attendance, "log_grouped_attendance", writes.log),
        patch.object(attendance, "save_daily_summary", writes.summary),
        patch.object(attendance, "save_marked_students", writes.marked),
        TestClient(app) as client,
    ):
        yield _confirm


def assert_nothing_written(db, writes):
    db.subjects.update_one.assert_not_awaited()
    db.subjects.bulk_write.assert_not_awaited()
    writes.log.assert_not_awaited()
    writes.summary.assert_not_awaited()


@pytest.mark.parametrize(
    "auth, status",
    [
        (None, 401),
        ({"Authorization": "Bearer not-a-token"}, 401),
        (headers(ENROLLED, "student"), 403),
        (headers(ObjectId()), 403),
    ],
    ids=["anonymous", "invalid token", "student", "teacher of another subject"],
)
def test_others_cannot_confirm(confirm, db, writes, auth, status):
    response = confirm(auth, present=[ENROLLED])
    assert response.status_code == status
    assert_nothing_written(db, writes)


@pytest.mark.parametrize("field", ["present", "absent"])
def test_students_must_be_enrolled(confirm, db, writes, field):
    response = confirm(headers(TEACHER), **{field: [ENROLLED, STRANGER]})
    assert response.status_code == 400
    assert str(STRANGER) in response.json()["detail"]
    assert str(ENROLLED) not in response.json()["detail"]
    assert_nothing_written(db, writes)


def test_teacher_of_the_subject_is_recorded(confirm, db, writes):
    response = confirm(headers(TEACHER), present=[ENROLLED], absent=[ENROLLED_TOO])
    assert response.status_code == 200
    assert response.json() == {"ok": True, "present_updated": 1, "absent_updated": 1}

    confirmed_by = {
        op._filter["students.student_id"]: op._doc["$set"][
            "students.$.attendance.lastConfirmedBy"
        ]
        for op in db.subjects.bulk_write.await_args.args[0]
    }
    assert confirmed_by == {ENROLLED: str(TEACHER), ENROLLED_TOO: str(TEACHER)}

    log = writes.log.await_args.kwargs
    assert log["teacher_id"] == TEACHER
    assert [s["markedBy"] for s in log["students"]] == [TEACHER]
    assert writes.summary.await_args.kwargs["teacher_id"] == TEACHER
    writes.marked.assert_awaited_once_with(SUBJECT, DATE, absent=[ENROLLED_TOO])
