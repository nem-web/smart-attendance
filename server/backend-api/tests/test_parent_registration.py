from datetime import datetime, timedelta, timezone

import pytest

from app.services.parent_invitation import (
    create_parent_invitation,
    hash_invitation_token,
)


def parent_payload(email="parent@example.com"):
    return {
        "role": "parent",
        "name": "Test Parent",
        "email": email,
        "password": "Password123",
        "college_name": "Test College",
    }


@pytest.mark.asyncio
async def test_parent_registration_success(client, db):
    payload = parent_payload()
    payload["invitation_token"] = await create_parent_invitation(db, payload["email"])
    payload["is_verified"] = True

    response = await client.post("/auth/register", json=payload)

    assert response.status_code == 200, response.text
    assert response.json()["role"] == "parent"

    user = await db.users.find_one({"email": payload["email"]})

    assert user is not None
    assert user["role"] == "parent"
    assert user["is_verified"] is False
    assert "invitation_token" not in user

    invitation = await db.parent_invitations.find_one(
        {"_id": hash_invitation_token(payload["invitation_token"])}
    )
    assert invitation["used_at"] is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["missing", "invalid", "expired", "wrong_recipient"]
)
async def test_parent_registration_rejects_invalid_invitation(client, db, scenario):
    payload = parent_payload()

    if scenario == "invalid":
        payload["invitation_token"] = "invalid-token"

    elif scenario == "expired":
        token = await create_parent_invitation(db, payload["email"])
        payload["invitation_token"] = token

        await db.parent_invitations.update_one(
            {"_id": hash_invitation_token(token)},
            {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(hours=1)}},
        )

    elif scenario == "wrong_recipient":
        payload["invitation_token"] = await create_parent_invitation(
            db, "another@example.com"
        )

    response = await client.post("/auth/register", json=payload)

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == (
        "Invalid, expired, or already-used parent invitation"
    )
    assert await db.users.find_one({"email": payload["email"]}) is None


@pytest.mark.asyncio
async def test_parent_registration_rejects_reused_invitation(client, db):
    payload = parent_payload()
    payload["invitation_token"] = await create_parent_invitation(db, payload["email"])

    first = await client.post("/auth/register", json=payload)
    second = await client.post("/auth/register", json=payload)

    assert first.status_code == 200, first.text
    assert second.status_code == 400, second.text
    assert await db.users.count_documents({"email": payload["email"]}) == 1


@pytest.mark.asyncio
async def test_parent_login_requires_verification(client, db):
    payload = parent_payload()
    payload["invitation_token"] = await create_parent_invitation(db, payload["email"])

    registered = await client.post("/auth/register", json=payload)
    assert registered.status_code == 200, registered.text

    response = await client.post(
        "/auth/login",
        json={
            "email": payload["email"],
            "password": payload["password"],
        },
    )

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_parent_login_after_email_verification(client, db):
    payload = parent_payload()
    payload["invitation_token"] = await create_parent_invitation(db, payload["email"])

    registered = await client.post("/auth/register", json=payload)
    assert registered.status_code == 200, registered.text

    user = await db.users.find_one({"email": payload["email"]})

    verified = await client.get(
        "/auth/verify-email",
        params={"token": user["verification_token"]},
        follow_redirects=False,
    )

    assert verified.status_code in (200, 302, 303, 307)

    user = await db.users.find_one({"email": payload["email"]})
    assert user["is_verified"] is True

    response = await client.post(
        "/auth/login",
        json={
            "email": payload["email"],
            "password": payload["password"],
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["role"] == "parent"
    assert response.json()["token"]
    assert response.json()["refresh_token"]


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["student", "teacher"])
async def test_existing_registration_roles(client, db, role):
    payload = parent_payload(f"{role}@example.com")
    payload["role"] = role

    if role == "student":
        payload.update(
            {
                "branch": "CSE",
                "roll": "12345",
                "year": "2",
            }
        )
    else:
        payload.update(
            {
                "employee_id": "EMP123",
                "phone": "9876543210",
                "branch": "CSE",
            }
        )

    response = await client.post("/auth/register", json=payload)

    assert response.status_code == 200, response.text
    assert response.json()["role"] == role

    user = await db.users.find_one({"email": payload["email"]})
    assert user is not None
    assert user["role"] == role

    collection = db.students if role == "student" else db.teachers
    assert await collection.count_documents({}) == 1


@pytest.mark.asyncio
async def test_parent_password_reset(client, db, monkeypatch):
    payload = parent_payload()
    payload["invitation_token"] = await create_parent_invitation(db, payload["email"])

    registered = await client.post("/auth/register", json=payload)
    assert registered.status_code == 200, registered.text

    user = await db.users.find_one({"email": payload["email"]})

    await client.get(
        "/auth/verify-email",
        params={"token": user["verification_token"]},
    )

    monkeypatch.setattr("app.api.routes.auth._generate_otp", lambda: "123456")

    response = await client.post(
        "/auth/forgot-password",
        json={"email": payload["email"]},
    )
    assert response.status_code == 200, response.text

    response = await client.post(
        "/auth/verify-otp",
        json={"email": payload["email"], "otp": "123456"},
    )
    assert response.status_code == 200, response.text

    response = await client.post(
        "/auth/reset-password",
        json={
            "email": payload["email"],
            "otp": "123456",
            "new_password": "NewPassword456",
        },
    )
    assert response.status_code == 200, response.text

    old_login = await client.post(
        "/auth/login",
        json={
            "email": payload["email"],
            "password": payload["password"],
        },
    )
    assert old_login.status_code == 401

    new_login = await client.post(
        "/auth/login",
        json={
            "email": payload["email"],
            "password": "NewPassword456",
        },
    )
    assert new_login.status_code == 200, new_login.text
    assert new_login.json()["role"] == "parent"


@pytest.mark.asyncio
async def test_parent_cannot_access_student_or_teacher_resources(client, db):
    from bson import ObjectId

    payload = parent_payload()
    payload["invitation_token"] = await create_parent_invitation(db, payload["email"])

    registered = await client.post("/auth/register", json=payload)
    assert registered.status_code == 200, registered.text

    user = await db.users.find_one({"email": payload["email"]})

    await client.get(
        "/auth/verify-email",
        params={"token": user["verification_token"]},
    )

    login = await client.post(
        "/auth/login",
        json={
            "email": payload["email"],
            "password": payload["password"],
        },
    )
    assert login.status_code == 200, login.text

    headers = {"Authorization": f"Bearer {login.json()['token']}"}

    student_id = ObjectId()

    await db.students.insert_one(
        {
            "userId": student_id,
            "name": "Unrelated Student",
        }
    )

    for path in [
        "/students/me/profile",
        "/students/me/today-schedule",
        f"/students/{student_id}/profile",
    ]:
        response = await client.get(path, headers=headers)
        assert response.status_code == 403, response.text

    response = await client.post(
        "/attendance/stop-session/test-session",
        headers=headers,
    )
    assert response.status_code == 403, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("email_verified", [False, None, True])
async def test_parent_google_email_verification(
    client, db, monkeypatch, email_verified
):
    from unittest.mock import AsyncMock, MagicMock
    from app.api.routes.auth import oauth

    payload = parent_payload()
    payload["invitation_token"] = await create_parent_invitation(db, payload["email"])

    registered = await client.post("/auth/register", json=payload)
    assert registered.status_code == 200, registered.text

    google = MagicMock()
    google.authorize_access_token = AsyncMock(
        return_value={"access_token": "mock-token"}
    )

    google_response = MagicMock()
    google_response.json.return_value = {
        "email": payload["email"],
        "email_verified": email_verified,
    }

    google.get = AsyncMock(return_value=google_response)
    monkeypatch.setattr(oauth, "google", google)

    response = await client.get(
        "/auth/google/callback",
        follow_redirects=False,
    )

    user = await db.users.find_one({"email": payload["email"]})

    if email_verified is True:
        assert response.status_code in (302, 303, 307)
        assert user["is_verified"] is True
        assert "role=parent" in response.headers["location"]
    else:
        assert response.status_code == 403, response.text
        assert user["is_verified"] is False


@pytest.mark.asyncio
async def test_duplicate_parent_registration_preserves_invitation(client, db):
    payload = parent_payload()
    payload["invitation_token"] = await create_parent_invitation(db, payload["email"])

    response = await client.post("/auth/register", json=payload)
    assert response.status_code == 200, response.text

    second_token = await create_parent_invitation(db, payload["email"])
    payload["invitation_token"] = second_token

    response = await client.post("/auth/register", json=payload)
    assert response.status_code == 400, response.text

    assert await db.users.count_documents({"email": payload["email"]}) == 1

    assert (
        await db.parent_invitations.count_documents(
            {"email": payload["email"], "used_at": None}
        )
        == 1
    )
