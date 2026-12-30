"""Unit tests for Stage 2.3.3 ML technical-failure audit producer (Issue #642)."""

from unittest.mock import AsyncMock, patch

import httpx
import mongomock
import pytest
from structlog.testing import capture_logs

from app.db.indexes import reset_security_event_indexes_ready
from app.schemas.attendance_security_event import (
    SecurityActorType,
    SecurityEventCategory,
    SecurityEventOutcome,
    SecurityEventType,
    SecurityReasonCode,
)
from app.services import ml_client as ml_client_module
from app.services.ml_client import MLClient
from app.services.security_audit import SECURITY_EVENTS_COLLECTION, SecurityAuditError

_TEST_IDEMPOTENCY_KEY = "ml-test-stable-idem-hmac-key-32bytes-ok!"


@pytest.fixture(autouse=True)
def _hmac_env(monkeypatch):
    reset_security_event_indexes_ready()
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    yield
    reset_security_event_indexes_ready()


class _Collection:
    def __init__(self, col):
        self._col = col

    async def index_information(self):
        return self._col.index_information()

    async def find_one(self, filter=None, *args, **kwargs):
        return self._col.find_one(filter or {}, *args, **kwargs)

    async def insert_one(self, doc):
        return self._col.insert_one(doc)


class _FakeDB:
    def __init__(self):
        self._db = mongomock.MongoClient().db
        sec = self._db[SECURITY_EVENTS_COLLECTION]
        sec.create_index("event_id", unique=True, name="idx_sec_event_id_unique")
        sec.create_index(
            [("source", 1), ("idempotency_fingerprint", 1)],
            unique=True,
            partialFilterExpression={"idempotency_fingerprint": {"$type": "string"}},
            name="idx_sec_source_idempotency_unique",
        )

    def __getitem__(self, name):
        return _Collection(self._db[name])

    def __getattr__(self, name):
        return _Collection(self._db[name])


def _setup_ml_client(monkeypatch):
    db = _FakeDB()
    monkeypatch.setattr(ml_client_module, "db", db)
    client = MLClient()
    client.api_key = "super-secret-ml-api-key"
    client.max_retries = 0
    client.timeout = 5.0
    return client, db


@pytest.mark.asyncio
async def test_missing_ml_api_key_emits_technical_failure_and_preserves_error(
    monkeypatch,
):
    client, db = _setup_ml_client(monkeypatch)
    client.api_key = None
    try:
        with capture_logs() as logs:
            with pytest.raises(RuntimeError, match="ML_API_KEY"):
                await client._make_request(
                    "POST", "/api/ml/detect-faces", {"image_base64": "raw-img-secret"}
                )
    finally:
        await client.close()

    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.ML_SERVICE_UNAVAILABLE.value
    assert ev["category"] == SecurityEventCategory.TECHNICAL_FAILURE.value
    assert ev["outcome_status"] == SecurityEventOutcome.FAILED.value
    assert ev["reason_code"] == SecurityReasonCode.ML_API_KEY_MISSING.value
    assert ev["actor_type"] == SecurityActorType.SYSTEM.value
    assert ev["metadata"]["ml_endpoint"] == "detect-faces"
    assert "raw-img-secret" not in str(ev)
    assert "raw-img-secret" not in str(logs)


@pytest.mark.asyncio
async def test_ml_timeout_emits_ml_timeout_with_timeout_ms_and_no_secret_leak(
    monkeypatch,
):
    client, db = _setup_ml_client(monkeypatch)
    client.client.request = AsyncMock(side_effect=httpx.ReadTimeout("timed out"))
    try:
        with capture_logs() as logs:
            with pytest.raises(Exception, match="ML Service timeout"):
                await client._make_request(
                    "POST", "/api/ml/batch-match", {"embedding": [0.123, 0.456]}
                )
    finally:
        await client.close()

    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.ML_TIMEOUT.value
    assert ev["category"] == SecurityEventCategory.TECHNICAL_FAILURE.value
    assert ev["reason_code"] == SecurityReasonCode.ML_TIMEOUT.value
    assert ev["metadata"]["ml_endpoint"] == "batch-match"
    assert ev["metadata"]["timeout_ms"] == 5000
    assert "super-secret-ml-api-key" not in str(ev)
    assert "0.123" not in str(ev)
    assert "super-secret-ml-api-key" not in str(logs)


@pytest.mark.asyncio
async def test_ml_connection_error_and_503_emit_ml_unavailable(monkeypatch):
    client, db = _setup_ml_client(monkeypatch)
    client.client.request = AsyncMock(
        side_effect=httpx.ConnectError("connection refused")
    )
    try:
        with pytest.raises(Exception, match="ML Service communication error"):
            await client._make_request("POST", "/api/ml/encode-face", {"a": 1})

        req = httpx.Request("POST", "http://ml/api/ml/detect-faces")
        resp_503 = httpx.Response(503, request=req, text="Service Unavailable")
        client.client.request = AsyncMock(
            side_effect=httpx.HTTPStatusError("503", request=req, response=resp_503)
        )
        with pytest.raises(Exception, match="ML Service error: 503"):
            await client._make_request("POST", "/api/ml/detect-faces", {"a": 1})
    finally:
        await client.close()

    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 2
    for ev in events:
        assert ev["event_type"] == SecurityEventType.ML_SERVICE_UNAVAILABLE.value
        assert ev["category"] == SecurityEventCategory.TECHNICAL_FAILURE.value
        assert ev["reason_code"] == SecurityReasonCode.ML_UNAVAILABLE.value
    assert events[1]["metadata"]["http_status"] == 503


@pytest.mark.asyncio
async def test_ml_http_500_emits_inference_failed_and_400_does_not(monkeypatch):
    client, db = _setup_ml_client(monkeypatch)
    req = httpx.Request("POST", "http://ml/api/ml/detect-faces")
    resp_500 = httpx.Response(500, request=req, text="Internal Error")
    resp_400 = httpx.Response(400, request=req, text="No face detected")
    try:
        client.client.request = AsyncMock(
            side_effect=httpx.HTTPStatusError("500", request=req, response=resp_500)
        )
        with pytest.raises(Exception, match="ML Service error: 500"):
            await client._make_request("POST", "/api/ml/detect-faces", {"a": 1})

        # 4xx ordinary invalid-user-input must not be logged as infra failure.
        client.client.request = AsyncMock(
            side_effect=httpx.HTTPStatusError("400", request=req, response=resp_400)
        )
        with pytest.raises(Exception, match="ML Service error: 400"):
            await client._make_request("POST", "/api/ml/detect-faces", {"a": 1})
    finally:
        await client.close()

    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    assert events[0]["event_type"] == SecurityEventType.ML_INFERENCE_FAILED.value
    assert events[0]["reason_code"] == SecurityReasonCode.ML_INFERENCE_ERROR.value
    assert events[0]["metadata"]["http_status"] == 500


@pytest.mark.asyncio
async def test_audit_db_failure_does_not_mask_original_ml_exception(monkeypatch):
    client, _ = _setup_ml_client(monkeypatch)
    client.client.request = AsyncMock(side_effect=httpx.ReadTimeout("timed out"))
    try:
        with patch(
            "app.services.ml_client.append_security_event",
            new=AsyncMock(side_effect=SecurityAuditError("audit db down")),
        ):
            with pytest.raises(Exception, match="ML Service timeout after 0 retries"):
                await client._make_request("POST", "/api/ml/detect-faces", {"a": 1})
    finally:
        await client.close()
