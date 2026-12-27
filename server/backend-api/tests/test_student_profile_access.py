"""A student profile is readable only by the student and by their teachers."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import mongomock
import pytest
from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import students
from app.utils.jwt_token import create_jwt

STUDENT = ObjectId()
OTHER_STUDENT = ObjectId()
TEACHER = ObjectId()
OTHER_TEACHER = ObjectId()
UNKNOWN = ObjectId()


@pytest.fixture
def lookup():
    """Stands in for the profile service, which is not what is tested here."""

    async def _profile(user_id):
        return {
            "userId": user_id,
            "name": "Test Student",
            "webauthn_credentials": [{"credential_id": "secret-key-id"}],
        }

    return AsyncMock(side_effect=_profile)


@pytest.fixture
def get_profile(lookup):
    subjects = mongomock.MongoClient().test.subjects
    subjects.insert_many(
        [
            {
                "professor_ids": [ObjectId(), TEACHER],
                "students": [{"student_id": ObjectId()}, {"student_id": STUDENT}],
            },
            {
                "professor_ids": [OTHER_TEACHER],
                "students": [{"student_id": OTHER_STUDENT}],
            },
        ]
    )
    db = SimpleNamespace(
        subjects=SimpleNamespace(find_one=AsyncMock(side_effect=subjects.find_one))
    )
    app = FastAPI()
    app.include_router(students.router)

    def _get(user_id, role, student_id=STUDENT):
        headers = (
            {"Authorization": f"Bearer {create_jwt(str(user_id), role)}"}
            if role
            else {}
        )
        return client.get(f"/students/{student_id}/profile", headers=headers)

    with (
        patch.object(students, "db", db),
        patch.object(students, "get_student_profile", lookup),
        TestClient(app) as client,
    ):
        yield _get


@pytest.mark.parametrize(
    "user_id, role",
    [(STUDENT, "student"), (TEACHER, "teacher")],
    ids=["the student", "a teacher of the student"],
)
def test_allowed_users_get_the_profile_without_credentials(get_profile, user_id, role):
    response = get_profile(user_id, role)
    assert response.status_code == 200
    assert response.json() == {"userId": str(STUDENT), "name": "Test Student"}


@pytest.mark.parametrize(
    "user_id, role, student_id, status",
    [
        (None, None, STUDENT, 401),
        (OTHER_STUDENT, "student", STUDENT, 403),
        (OTHER_TEACHER, "teacher", STUDENT, 403),
        (UNKNOWN, "parent", STUDENT, 403),
        (STUDENT, "parent", STUDENT, 403),
        (TEACHER, "teacher", UNKNOWN, 403),
        (TEACHER, "teacher", "not-an-id", 404),
    ],
    ids=[
        "anonymous",
        "another student",
        "teacher of other students",
        "parent without a relationship",
        "own ID with another role",
        "unknown student",
        "invalid ID",
    ],
)
def test_everyone_else_is_refused(
    get_profile, lookup, user_id, role, student_id, status
):
    assert get_profile(user_id, role, student_id).status_code == status
    lookup.assert_not_awaited()


def test_missing_profile_returns_404(get_profile, lookup):
    lookup.side_effect = None
    lookup.return_value = None
    assert get_profile(STUDENT, "student").status_code == 404
