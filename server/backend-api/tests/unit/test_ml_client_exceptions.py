"""Unit tests for typed MLClient exceptions and timeout propagation (#645)."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.services import ml_client as ml_client_module
from app.services.ml_client import (
    MLClient,
    MLServiceError,
    MLTimeoutError,
    MLUnavailableError,
)


def _make_client() -> MLClient:
    client = MLClient()
    client.api_key = "test-secret-ml-key"
    client.max_retries = 0
    client.timeout = 5.0
    return client


@pytest.mark.asyncio
async def test_ml_client_raises_ml_timeout_error_without_leaking_payload(monkeypatch):
    client = _make_client()
    client.client.request = AsyncMock(side_effect=httpx.ReadTimeout("read timed out"))
    monkeypatch.setattr(
        ml_client_module, "_emit_ml_security_event", AsyncMock(return_value=None)
    )
    try:
        with pytest.raises(MLTimeoutError) as exc_info:
            await client.detect_faces(
                image_base64="SECRET_RAW_FRAME_BASE64",
                timeout=2.5,
            )
        assert isinstance(exc_info.value, MLServiceError)
        assert exc_info.value.reason == "ml_timeout"
        assert "SECRET_RAW_FRAME_BASE64" not in str(exc_info.value)
        assert client.client.request.await_args.kwargs["timeout"] == 2.5
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_ml_client_raises_ml_unavailable_on_503_and_connect_error(monkeypatch):
    client = _make_client()
    monkeypatch.setattr(
        ml_client_module, "_emit_ml_security_event", AsyncMock(return_value=None)
    )
    req = httpx.Request("POST", "http://ml/api/ml/detect-faces")
    resp_503 = httpx.Response(
        503,
        request=req,
        text="SENSITIVE_UPSTREAM_BODY",
    )
    try:
        client.client.request = AsyncMock(
            side_effect=httpx.HTTPStatusError("503", request=req, response=resp_503)
        )
        with pytest.raises(MLUnavailableError) as exc_503:
            await client.detect_faces("SECRET_IMG")
        assert isinstance(exc_503.value, MLServiceError)
        assert exc_503.value.reason == "ml_unavailable"
        assert "SENSITIVE_UPSTREAM_BODY" not in str(exc_503.value)

        client.client.request = AsyncMock(
            side_effect=httpx.ConnectError("connection refused")
        )
        with pytest.raises(MLUnavailableError) as exc_conn:
            await client.batch_match(
                detected_faces=[{"embedding": [0.1, 0.2]}],
                candidate_embeddings=[{"student_id": "s1", "embeddings": [[0.1, 0.2]]}],
                timeout=3.0,
            )
        assert isinstance(exc_conn.value, MLServiceError)
        assert exc_conn.value.reason == "ml_unavailable"
        assert client.client.request.await_args.kwargs["timeout"] == 3.0
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_ml_client_missing_api_key_raises_ml_unavailable(monkeypatch):
    client = _make_client()
    client.api_key = None
    monkeypatch.setattr(
        ml_client_module, "_emit_ml_security_event", AsyncMock(return_value=None)
    )
    try:
        with pytest.raises(MLUnavailableError) as exc_info:
            await client.detect_faces("img")
        assert isinstance(exc_info.value, MLServiceError)
        assert exc_info.value.reason == "ml_unavailable"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_ml_client_passes_timeout_on_success(monkeypatch):
    client = _make_client()
    monkeypatch.setattr(
        ml_client_module, "_emit_ml_security_event", AsyncMock(return_value=None)
    )
    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.raise_for_status = MagicMock()
    ok_resp.json.return_value = {"success": True, "faces": []}
    client.client.request = AsyncMock(return_value=ok_resp)
    try:
        with patch.object(
            ml_client_module, "get_security_correlation_id", return_value=None
        ):
            res = await client.detect_faces("img", timeout=4.2)
        assert res["success"] is True
        assert client.client.request.await_args.kwargs["timeout"] == 4.2
    finally:
        await client.close()
