"""Registration must email a link that verifies the account (Issue #685)."""

from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import pytest

from app.core import config
from app.services.parent_invitation import create_parent_invitation

EMAIL = "new-user@example.com"

ROLE_FIELDS = {
    "teacher": {"employee_id": "EMP001", "phone": "1234567890"},
    "student": {"branch": "CSE", "roll": "1", "year": "1"},
    "parent": {},
}


async def register(client, db, role):
    payload = {
        "role": role,
        "name": "New User",
        "email": EMAIL,
        "password": "Password123",
        "college_name": "Test College",
        **ROLE_FIELDS[role],
    }
    if role == "parent":
        payload["invitation_token"] = await create_parent_invitation(db, EMAIL)
    with patch(
        "app.api.routes.auth.BrevoEmailService.send_verification_email",
        new_callable=AsyncMock,
    ) as send:
        response = await client.post("/auth/register", json=payload)
    assert response.status_code == 200, response.text
    return send


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ROLE_FIELDS)
@pytest.mark.parametrize("base_url", ["http://test", "http://test/", "http://test/api"])
async def test_emailed_link_verifies_the_account(
    client, db, monkeypatch, role, base_url
):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setattr(config, "BACKEND_BASE_URL", base_url)

    send = await register(client, db, role)
    send.assert_awaited_once()
    link = send.await_args.args[2]
    assert urlsplit(link).path == "/api/auth/verify-email"

    assert not (await db.users.find_one({"email": EMAIL}))["is_verified"]
    # Follow the link exactly as it appears in the email.
    response = await client.get(link, follow_redirects=False)

    assert response.status_code == 307, response.text
    assert (await db.users.find_one({"email": EMAIL}))["is_verified"]


@pytest.mark.asyncio
async def test_registration_without_base_url_sends_no_broken_link(
    client, db, monkeypatch
):
    monkeypatch.setattr(config, "BACKEND_BASE_URL", None)

    send = await register(client, db, "teacher")

    send.assert_not_called()
    assert await db.users.find_one({"email": EMAIL}) is not None
