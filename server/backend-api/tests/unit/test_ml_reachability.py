from unittest.mock import AsyncMock

import httpx
import pytest

from app.api.routes import health


@pytest.mark.asyncio
@pytest.mark.parametrize("code, status", [(200, "healthy"), (503, "unhealthy")])
async def test_detailed_health_reports_ml_reachability(monkeypatch, code, status):
    local_check = AsyncMock(return_value={"healthy": True})
    monkeypatch.setattr(health, "check_database", local_check)
    monkeypatch.setattr(health, "check_storage", local_check)
    monkeypatch.setenv("ML_SERVICE_URL", "http://ml")
    get = AsyncMock(return_value=httpx.Response(code))
    monkeypatch.setattr(httpx.AsyncClient, "get", get)

    result = await health.detailed_health()

    get.assert_awaited_once_with("http://ml/health")
    assert result["checks"]["ml_service"]["scope"] == "reachability"
    assert result["checks"]["ml_service"]["status"] == status
    assert result["status"] == status
