import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


client = TestClient(app)


@pytest.mark.parametrize("path", ["/", "/health"])
def test_valid_api_key(path):
    response = client.get(
        path,
        headers={"X-API-Key": settings.ML_API_KEY},
    )
    assert response.status_code == 200


@pytest.mark.parametrize("path", ["/", "/health"])
def test_missing_api_key(path):
    response = client.get(path)
    assert response.status_code == 401


@pytest.mark.parametrize("key", ["incorrect-key", "dev-ml-key", ""])
@pytest.mark.parametrize("path", ["/", "/health"])
def test_invalid_api_key(path, key):
    response = client.get(
        path,
        headers={"X-API-Key": key},
    )
    assert response.status_code == 401