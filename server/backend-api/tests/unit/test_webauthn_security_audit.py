"""Route-level security-audit regression tests for WebAuthn endpoints (Issue #642)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from bson import ObjectId
from fastapi import HTTPException
import pytest

from app.api.routes import webauthn as webauthn_route


@pytest.mark.asyncio
async def test_authenticate_verify_emits_single_rejection_event_on_inactive_device(
    monkeypatch,
):
    user_oid = ObjectId()
    user_doc = {"_id": user_oid, "role": "student", "is_verified": True}
    credential_id = "cred-inactive-001"
    fake_request = SimpleNamespace(headers={"origin": "https://app.example.com"})

    mock_emit = AsyncMock()
    mock_verify_auth = AsyncMock()
    mock_parse = MagicMock()

    monkeypatch.setattr(webauthn_route, "_load_user", AsyncMock(return_value=user_doc))
    monkeypatch.setattr(webauthn_route, "get_status", AsyncMock(return_value={}))
    monkeypatch.setattr(
        webauthn_route, "is_registry_active", AsyncMock(return_value=False)
    )
    monkeypatch.setattr(webauthn_route, "emit_device_auth_rejection_event", mock_emit)
    monkeypatch.setattr(
        webauthn_route, "get_rp_id", MagicMock(return_value="example.com")
    )
    monkeypatch.setattr(webauthn_route, "verify_auth_response", mock_verify_auth)
    monkeypatch.setattr(
        webauthn_route, "parse_authentication_credential_json", mock_parse
    )

    with pytest.raises(HTTPException) as exc_info:
        await webauthn_route.authenticate_verify(
            request=fake_request,
            body={"id": credential_id},
            current_user={"id": str(user_oid), "role": "student"},
        )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "This attendance device is not the active device"
    mock_emit.assert_awaited_once_with(webauthn_route.db, user_oid, credential_id)
    mock_parse.assert_not_called()
    mock_verify_auth.assert_not_called()
