"""
Unit tests for the resend-verification endpoint (Issue #581).
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.routes.auth import router
from app.core import config
from app.core.limiter import limiter


@pytest.fixture(autouse=True)
def backend_base_url(monkeypatch):
    monkeypatch.setattr(config, "BACKEND_BASE_URL", "http://localhost:8000")


@pytest.fixture(autouse=True)
def mock_deps():
    """Mock database and email service."""
    with patch("app.api.routes.auth.db") as mock_db:
        with patch("app.api.routes.auth.BrevoEmailService") as mock_brevo:
            yield mock_db, mock_brevo


@pytest.fixture
def client(mock_deps, monkeypatch):
    """FastAPI test client with isolated auth dependencies."""
    import sys

    from fastapi.testclient import TestClient

    # Temporarily disable rate limiting.
    monkeypatch.setattr(limiter, "enabled", False)

    # Temporarily replace the MongoDB module.
    # Pytest restores the original module after each test.
    mock_mongo = MagicMock()
    mock_mongo.db = mock_deps[0]

    monkeypatch.setitem(
        sys.modules,
        "app.db.mongo",
        mock_mongo,
    )

    app = FastAPI()
    app.include_router(router)

    return TestClient(app)


def test_resend_verification_success(client, mock_deps):
    """An eligible user receives a new verification email."""
    mock_db, mock_brevo = mock_deps

    mock_db.users.find_one = AsyncMock(
        return_value={
            "_id": "user123",
            "email": "user@example.com",
            "name": "Test User",
            "is_verified": False,
            "verification_token": "old-token",
            "verification_expiry": datetime.now(timezone.utc) + timedelta(hours=1),
        }
    )

    mock_db.users.update_one = AsyncMock()
    mock_brevo.send_verification_email = AsyncMock()

    response = client.post(
        "/auth/resend-verification",
        params={"email": "user@example.com"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "message": "If an eligible account exists, a verification email will be sent."
    }

    mock_db.users.update_one.assert_called_once()

    update = mock_db.users.update_one.call_args[0][1]["$set"]

    assert update["verification_token"] != "old-token"
    assert update["verification_expiry"] > datetime.now(timezone.utc)

    mock_brevo.send_verification_email.assert_awaited_once()

    email_args = mock_brevo.send_verification_email.call_args.kwargs

    assert email_args["to_email"] == "user@example.com"
    assert email_args["user"] == "Test User"
    assert update["verification_token"] in email_args["verification_link"]


@pytest.mark.parametrize(
    "user",
    [
        None,
        {
            "_id": "user123",
            "email": "user@example.com",
            "is_verified": True,
        },
    ],
    ids=["unknown-user", "already-verified-user"],
)
def test_resend_verification_non_eligible_user(client, mock_deps, user):
    """Unknown and already-verified users receive the same response."""
    mock_db, mock_brevo = mock_deps

    mock_db.users.find_one = AsyncMock(return_value=user)
    mock_db.users.update_one = AsyncMock()
    mock_brevo.send_verification_email = AsyncMock()

    response = client.post(
        "/auth/resend-verification",
        params={"email": "user@example.com"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "message": "If an eligible account exists, a verification email will be sent."
    }

    mock_db.users.update_one.assert_not_called()
    mock_brevo.send_verification_email.assert_not_awaited()


def test_resend_verification_email_failure_restores_old_token(client, mock_deps):
    """A provider failure restores the previous verification token."""
    mock_db, mock_brevo = mock_deps

    old_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    mock_db.users.find_one = AsyncMock(
        return_value={
            "_id": "user123",
            "email": "user@example.com",
            "name": "Test User",
            "is_verified": False,
            "verification_token": "old-token",
            "verification_expiry": old_expiry,
        }
    )

    mock_db.users.update_one = AsyncMock()
    mock_brevo.send_verification_email = AsyncMock(
        side_effect=Exception("Email provider unavailable")
    )

    response = client.post(
        "/auth/resend-verification",
        params={"email": "user@example.com"},
    )

    assert response.status_code == 200
    assert mock_db.users.update_one.await_count == 2

    rollback_filter = mock_db.users.update_one.call_args_list[1][0][0]
    rollback_update = mock_db.users.update_one.call_args_list[1][0][1]

    assert rollback_filter["verification_token"] != "old-token"
    assert rollback_update["$set"]["verification_token"] == "old-token"
    assert rollback_update["$set"]["verification_expiry"] == old_expiry


@pytest.mark.asyncio
async def test_resend_verification_rate_limiting(mock_deps):
    """The resend-verification endpoint allows only 5 requests per minute."""
    mock_db, mock_brevo = mock_deps

    mock_db.users.find_one = AsyncMock(return_value=None)

    app = FastAPI()
    app.include_router(router)

    original = limiter.enabled
    limiter.enabled = True

    try:
        transport = ASGITransport(
            app=app,
            client=("192.168.10.50", 12345),
        )

        async with AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            for _ in range(5):
                response = await client.post(
                    "/auth/resend-verification",
                    params={"email": "test@example.com"},
                )

                assert response.status_code == 200

            response = await client.post(
                "/auth/resend-verification",
                params={"email": "test@example.com"},
            )

            assert response.status_code == 429

    finally:
        limiter.enabled = original


def test_resend_verification_replaces_expired_token(client, mock_deps):
    """An expired verification token is replaced with a fresh token."""
    mock_db, mock_brevo = mock_deps

    mock_db.users.find_one = AsyncMock(
        return_value={
            "_id": "user123",
            "email": "user@example.com",
            "name": "Test User",
            "is_verified": False,
            "verification_token": "expired-token",
            "verification_expiry": datetime.now(timezone.utc) - timedelta(hours=1),
        }
    )

    mock_db.users.update_one = AsyncMock()
    mock_brevo.send_verification_email = AsyncMock()

    response = client.post(
        "/auth/resend-verification",
        params={"email": "user@example.com"},
    )

    assert response.status_code == 200

    update = mock_db.users.update_one.call_args[0][1]["$set"]

    assert update["verification_token"] != "expired-token"
    assert update["verification_expiry"] > datetime.now(timezone.utc)

    mock_brevo.send_verification_email.assert_awaited_once()


def test_resend_verification_failure_without_old_token(client, mock_deps):
    """A failed email send removes the newly generated token."""
    mock_db, mock_brevo = mock_deps

    mock_db.users.find_one = AsyncMock(
        return_value={
            "_id": "user123",
            "email": "user@example.com",
            "name": "Test User",
            "is_verified": False,
        }
    )

    mock_db.users.update_one = AsyncMock()
    mock_brevo.send_verification_email = AsyncMock(
        side_effect=Exception("Email provider unavailable")
    )

    response = client.post(
        "/auth/resend-verification",
        params={"email": "user@example.com"},
    )

    assert response.status_code == 200
    assert mock_db.users.update_one.await_count == 2

    rollback_filter = mock_db.users.update_one.call_args_list[1][0][0]
    rollback_update = mock_db.users.update_one.call_args_list[1][0][1]

    assert rollback_filter["verification_token"]

    assert rollback_update["$unset"] == {
        "verification_token": "",
        "verification_expiry": "",
    }


def test_resend_response_is_sent_before_email_delivery(mock_deps):
    """The HTTP response must be sent before the email provider is called."""
    from fastapi.testclient import TestClient

    mock_db, mock_brevo = mock_deps

    mock_db.users.find_one = AsyncMock(
        return_value={
            "_id": "user123",
            "email": "user@example.com",
            "name": "Test User",
            "is_verified": False,
        }
    )

    mock_db.users.update_one = AsyncMock()

    response_body_sent = [False]
    email_called_after_response = [False]

    class ResponseSentMiddleware:
        def __init__(self, app, response_state):
            self.app = app
            self.response_state = response_state

        async def __call__(self, scope, receive, send):
            async def send_wrapper(message):
                if message["type"] == "http.response.body":
                    self.response_state[0] = True

                await send(message)

            await self.app(scope, receive, send_wrapper)

    async def send_email(**kwargs):
        assert response_body_sent[0], (
            "Email delivery started before the HTTP response was sent"
        )

        email_called_after_response[0] = True

    mock_brevo.send_verification_email = AsyncMock(side_effect=send_email)

    app = FastAPI()

    app.add_middleware(
        ResponseSentMiddleware,
        response_state=response_body_sent,
    )

    app.include_router(router)

    original = limiter.enabled
    limiter.enabled = False

    try:
        with TestClient(app) as test_client:
            response = test_client.post(
                "/auth/resend-verification",
                params={"email": "user@example.com"},
            )

        assert response.status_code == 200
        assert email_called_after_response[0]

        mock_brevo.send_verification_email.assert_awaited_once()

    finally:
        limiter.enabled = original


# ---- Issue #685: links must reach the mounted /api/auth/verify-email route ----


@pytest.mark.parametrize(
    "base_url",
    [
        "http://localhost:8000",
        "http://localhost:8000/",
        "http://localhost:8000/api",
        "http://localhost:8000/api/",
        " http://localhost:8000 ",
    ],
)
def test_verification_link_has_exactly_one_api_prefix(monkeypatch, base_url):
    monkeypatch.setattr(config, "BACKEND_BASE_URL", base_url)

    assert (
        config.build_verification_link("tok")
        == "http://localhost:8000/api/auth/verify-email?token=tok"
    )


@pytest.mark.parametrize("base_url", [None, "", "   ", "/", "/api"])
def test_verification_link_reports_missing_base_url(monkeypatch, caplog, base_url):
    monkeypatch.setattr(config, "BACKEND_BASE_URL", base_url)

    assert config.build_verification_link("tok") is None
    assert "BACKEND_BASE_URL is not set" in caplog.text


def test_resend_emails_the_mounted_route(client, mock_deps, monkeypatch):
    monkeypatch.setattr(config, "BACKEND_BASE_URL", "https://api.example.com/")
    mock_db, mock_brevo = mock_deps
    mock_db.users.find_one = AsyncMock(
        return_value={"_id": "user123", "name": "Test User", "is_verified": False}
    )
    mock_db.users.update_one = AsyncMock()
    mock_brevo.send_verification_email = AsyncMock()

    client.post("/auth/resend-verification", params={"email": "user@example.com"})

    token = mock_db.users.update_one.call_args[0][1]["$set"]["verification_token"]
    link = mock_brevo.send_verification_email.call_args.kwargs["verification_link"]
    assert link == f"https://api.example.com/api/auth/verify-email?token={token}"


def test_resend_without_base_url_keeps_the_old_token(client, mock_deps, monkeypatch):
    monkeypatch.setattr(config, "BACKEND_BASE_URL", None)
    mock_db, mock_brevo = mock_deps
    mock_db.users.find_one = AsyncMock(
        return_value={"_id": "user123", "name": "Test User", "is_verified": False}
    )
    mock_db.users.update_one = AsyncMock()
    mock_brevo.send_verification_email = AsyncMock()

    response = client.post(
        "/auth/resend-verification", params={"email": "user@example.com"}
    )

    # Same answer as for any other address, so nothing leaks about the account.
    assert response.status_code == 200
    mock_db.users.update_one.assert_not_called()
    mock_brevo.send_verification_email.assert_not_called()


def test_resend_verification_falls_back_to_normalized_email(client, mock_deps):
    """Mixed-case resend requests match parent accounts stored in lowercase."""
    mock_db, mock_brevo = mock_deps
    parent_user = {
        "_id": "parent123",
        "email": "parent@example.com",
        "email_normalized": "parent@example.com",
        "name": "Test Parent",
        "is_verified": False,
        "verification_token": "old-token",
        "verification_expiry": datetime.now(timezone.utc) + timedelta(hours=1),
    }

    async def fake_find_one(query):
        if query == {"email_normalized": "parent@example.com"}:
            return parent_user
        return None

    mock_db.users.find_one = AsyncMock(side_effect=fake_find_one)
    mock_db.users.update_one = AsyncMock()
    mock_brevo.send_verification_email = AsyncMock()

    response = client.post(
        "/auth/resend-verification",
        params={"email": "Parent@Example.COM"},
    )

    assert response.status_code == 200
    mock_db.users.update_one.assert_called_once()
    mock_brevo.send_verification_email.assert_awaited_once()
    assert (
        mock_brevo.send_verification_email.call_args.kwargs["to_email"]
        == "parent@example.com"
    )
