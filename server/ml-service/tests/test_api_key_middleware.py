import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


client = TestClient(app)


@pytest.mark.parametrize("path", ["/", "/health/detailed"])
def test_valid_api_key(path):
    response = client.get(
        path,
        headers={"X-API-Key": settings.ML_API_KEY},
    )
    assert response.status_code == 200


@pytest.mark.parametrize("path", ["/", "/health/detailed"])
def test_missing_api_key(path):
    response = client.get(path)
    assert response.status_code == 401


@pytest.mark.parametrize("key", ["incorrect-key", "dev-ml-key", ""])
@pytest.mark.parametrize("path", ["/", "/health/detailed"])
def test_invalid_api_key(path, key):
    response = client.get(
        path,
        headers={"X-API-Key": key},
    )
    assert response.status_code == 401


def test_public_liveness():
    response = client.get("/health")
    assert response.status_code == 200
    assert set(response.json()) == {"status", "timestamp"}
    assert response.json()["status"] == "healthy"


def test_detailed_health_storage_failure(monkeypatch):
    def fail_disk_usage(path):
        raise OSError("storage unavailable")

    monkeypatch.setattr("app.api.routes.health.shutil.disk_usage", fail_disk_usage)
    response = client.get(
        "/health/detailed", headers={"X-API-Key": settings.ML_API_KEY}
    )
    assert response.status_code == 200
    assert response.json()["checks"]["storage"]["healthy"] is False
    assert response.json()["status"] == "unhealthy"
