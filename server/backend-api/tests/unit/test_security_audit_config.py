"""Unit tests for security-audit configuration validation and health reporting (#642)."""

from unittest.mock import AsyncMock

import pytest

from app.api.routes import health
from app.core import config
from app.main import app, lifespan

_STRONG_KEY_A = "config-test-idempotency-hmac-key-32b!!"
_STRONG_KEY_B = "config-test-pseudonym-hmac-key-32bytes!"


def test_security_audit_config_status_missing_and_invalid(monkeypatch):
    monkeypatch.delenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", raising=False)
    monkeypatch.delenv("SECURITY_AUDIT_HMAC_KEY", raising=False)
    monkeypatch.setattr(config, "SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", "")
    monkeypatch.setattr(config, "SECURITY_AUDIT_HMAC_KEY", "")

    missing_status = config.get_security_audit_config_status()
    assert missing_status["configured"] is False
    assert "SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY" in missing_status["missing"]
    assert "SECURITY_AUDIT_HMAC_KEY" in missing_status["missing"]

    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", "short-secret")
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY", "tiny")
    invalid_status = config.get_security_audit_config_status()
    assert invalid_status["configured"] is False
    assert len(invalid_status["invalid"]) == 2
    assert "short-secret" not in str(invalid_status)
    assert "tiny" not in str(invalid_status)

    with pytest.raises(RuntimeError, match="Security audit HMAC configuration") as exc:
        config.ensure_security_audit_config_ready()
    assert "short-secret" not in str(exc.value)
    assert "tiny" not in str(exc.value)


def test_security_audit_config_status_valid(monkeypatch):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _STRONG_KEY_A)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY", _STRONG_KEY_B)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY_VERSION", "v1")

    status = config.ensure_security_audit_config_ready()
    assert status["configured"] is True
    assert status["missing"] == []
    assert status["invalid"] == []
    assert status["key_version"] == "v1"


@pytest.mark.asyncio
async def test_lifespan_fails_fast_in_production_when_audit_keys_missing(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", raising=False)
    monkeypatch.delenv("SECURITY_AUDIT_HMAC_KEY", raising=False)
    monkeypatch.setattr(config, "SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", "")
    monkeypatch.setattr(config, "SECURITY_AUDIT_HMAC_KEY", "")

    with pytest.raises(RuntimeError, match="Security audit HMAC configuration"):
        async with lifespan(app):
            pass


@pytest.mark.asyncio
async def test_detailed_health_reports_security_audit_status(monkeypatch):
    ok = AsyncMock(return_value={"status": "healthy", "healthy": True})
    monkeypatch.setattr(health, "check_database", ok)
    monkeypatch.setattr(health, "check_ml_service", ok)
    monkeypatch.setattr(health, "check_storage", ok)

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", raising=False)
    monkeypatch.delenv("SECURITY_AUDIT_HMAC_KEY", raising=False)
    monkeypatch.setattr(config, "SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", "")
    monkeypatch.setattr(config, "SECURITY_AUDIT_HMAC_KEY", "")

    unhealthy = await health.detailed_health()
    assert unhealthy["checks"]["security_audit"]["healthy"] is False
    assert unhealthy["status"] == "unhealthy"

    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _STRONG_KEY_A)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY", _STRONG_KEY_B)
    healthy = await health.detailed_health()
    assert healthy["checks"]["security_audit"]["healthy"] is True
    assert healthy["status"] == "healthy"
