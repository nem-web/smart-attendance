import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import verify_api_key


app = FastAPI()


@app.get("/protected")
async def protected(key=Depends(verify_api_key)):
    return {"authenticated": True}


client = TestClient(app)


def test_valid_api_key():
    response = client.get(
        "/protected",
        headers={"X-API-Key": settings.ML_API_KEY},
    )
    assert response.status_code == 200
    assert response.json() == {"authenticated": True}


def test_missing_api_key():
    response = client.get("/protected")
    assert response.status_code == 401


@pytest.mark.parametrize(
    "key", ["incorrect-key", "dev-ml-key", "", " "]
)
def test_invalid_api_key(key):
    response = client.get(
        "/protected",
        headers={"X-API-Key": key},
    )
    assert response.status_code == 401