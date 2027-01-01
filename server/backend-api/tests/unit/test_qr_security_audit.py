"""Test-first unit tests for Stage 2.3.2 QR security-event integration (Issue #642)."""

import asyncio
import base64
from contextlib import asynccontextmanager
import time
from unittest.mock import AsyncMock, MagicMock, patch

from bson import ObjectId
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
import mongomock
import pytest
from structlog.testing import capture_logs

from app.api.routes.qr import qr_attendance_router
from app.core.security import get_current_user
from app.db.indexes import reset_security_event_indexes_ready
from app.middleware.correlation import CorrelationIdMiddleware
from app.schemas.attendance_security_event import (
    SecurityEventCategory,
    SecurityEventOutcome,
    SecurityEventType,
    SecurityReasonCode,
)
from app.services import qr_service
from app.services.security_audit import (
    SECURITY_EVENTS_COLLECTION,
    SecurityAuditError,
    hmac_digest,
)
from app.utils.qr_token import create_qr_token

_TEST_IDEMPOTENCY_KEY = "qr-test-stable-idem-hmac-key-32bytes-ok!"
_TEST_HMAC_KEY = "qr-test-pseudonym-hmac-key-32bytes-ok!!"


@pytest.fixture(autouse=True)
def _hmac_env(monkeypatch):
    reset_security_event_indexes_ready()
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY", _TEST_HMAC_KEY)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY_VERSION", "v1")
    monkeypatch.delenv("SECURITY_AUDIT_HMAC_PREVIOUS_KEYS", raising=False)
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

    async def create_index(self, *args, **kwargs):
        return self._col.create_index(*args, **kwargs)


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


def _setup_qr_env(monkeypatch):
    db = _FakeDB()
    monkeypatch.setattr(qr_service, "db", db)
    monkeypatch.setattr(qr_service, "qr_attendance_col", db["qr_attendance"])
    monkeypatch.setattr(qr_service, "ensure_qr_attendance_indexes", AsyncMock())
    return db


def _mock_session_lock(monkeypatch, *, live=None):
    @asynccontextmanager
    async def _noop_lock(_session_id):
        yield

    monkeypatch.setattr(qr_service.sessions, "_acquire_session_lock", _noop_lock)
    monkeypatch.setattr(
        qr_service.sessions,
        "require_qr_session",
        MagicMock(return_value=live or {"lat": 12.9, "lon": 77.6}),
    )


@pytest.mark.asyncio
async def test_expired_qr_token_emits_single_qr_expired_attempt(monkeypatch):
    db = _setup_qr_env(monkeypatch)
    course_id = str(ObjectId())
    teacher_id = str(ObjectId())
    student_id = str(ObjectId())
    token = create_qr_token(course_id, teacher_id, "sess-exp", "gen-1")
    expired_now = time.time() + 60.0

    with (
        patch("app.services.qr_service.time.time", return_value=expired_now),
        capture_logs() as logs,
    ):
        with pytest.raises(HTTPException) as exc_info:
            await qr_service.validate_qr_and_mark(token, student_id)

    assert exc_info.value.status_code == 400
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.QR_EXPIRED_ATTEMPT.value
    assert ev["category"] == SecurityEventCategory.SECURITY_REJECTION.value
    assert ev["outcome_status"] == SecurityEventOutcome.REJECTED.value
    assert ev["reason_code"] == SecurityReasonCode.QR_EXPIRED.value
    assert ev["actor_id"] == student_id
    assert token not in str(ev)
    assert token not in str(logs)


@pytest.mark.asyncio
async def test_future_dated_qr_token_emits_qr_invalid_attempt_with_future_timestamp(
    monkeypatch,
):
    db = _setup_qr_env(monkeypatch)
    course_id = str(ObjectId())
    teacher_id = str(ObjectId())
    student_id = str(ObjectId())
    token = create_qr_token(course_id, teacher_id, "sess-future", "gen-1")
    earlier_now = time.time() - 60.0

    with (
        patch("app.utils.qr_token.time.time", return_value=earlier_now),
        patch("app.services.qr_service.time.time", return_value=earlier_now),
        capture_logs() as logs,
    ):
        with pytest.raises(HTTPException) as exc_info:
            await qr_service.validate_qr_and_mark(token, student_id)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Invalid QR token"
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.QR_INVALID_ATTEMPT.value
    assert ev["reason_code"] == SecurityReasonCode.QR_FUTURE_TIMESTAMP.value
    assert ev["actor_id"] == student_id
    assert token not in str(ev)
    assert token not in str(logs)


@pytest.mark.asyncio
async def test_malformed_qr_token_emits_qr_invalid_attempt(monkeypatch):
    db = _setup_qr_env(monkeypatch)
    student_id = str(ObjectId())
    malformed_token = "not-a-jwt-at-all"

    with capture_logs() as logs:
        with pytest.raises(HTTPException) as exc_info:
            await qr_service.validate_qr_and_mark(malformed_token, student_id)

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Invalid QR token"
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.QR_INVALID_ATTEMPT.value
    assert ev["reason_code"] == SecurityReasonCode.QR_INVALID_TOKEN.value
    assert ev["actor_id"] == student_id
    assert malformed_token not in str(ev)
    assert malformed_token not in str(logs)


@pytest.mark.asyncio
async def test_invalid_signature_emits_single_qr_invalid_attempt_without_trusting_claims(
    monkeypatch,
):
    db = _setup_qr_env(monkeypatch)
    student_id = str(ObjectId())
    header_b64 = base64.urlsafe_b64encode(b'{"alg":"HS256"}').rstrip(b"=").decode()
    payload_b64 = base64.urlsafe_b64encode(b'{"nonce":"raw"}').rstrip(b"=").decode()
    bad_token = ".".join((header_b64, payload_b64, "bad-sig"))

    with capture_logs() as logs:
        with pytest.raises(HTTPException) as exc_info:
            await qr_service.validate_qr_and_mark(bad_token, student_id)

    assert exc_info.value.status_code == 400
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.QR_INVALID_ATTEMPT.value
    assert ev["reason_code"] == SecurityReasonCode.QR_INVALID_TOKEN.value
    assert ev["actor_id"] == student_id
    assert bad_token not in str(ev)
    assert bad_token not in str(logs)


@pytest.mark.asyncio
async def test_unauthorized_teacher_generate_emits_qr_unauthorized_attempt(
    monkeypatch,
):
    db = _setup_qr_env(monkeypatch)
    _mock_session_lock(monkeypatch)
    course_oid = ObjectId()
    owner_teacher = ObjectId()
    other_teacher = str(ObjectId())
    db._db.subjects.insert_one({"_id": course_oid, "professor_ids": [owner_teacher]})

    with pytest.raises(HTTPException) as exc_info:
        await qr_service.generate_qr_for_course(
            str(course_oid), other_teacher, "sess-1", "gen-1"
        )

    assert exc_info.value.status_code == 403
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.QR_UNAUTHORIZED_ATTEMPT.value
    assert ev["reason_code"] == SecurityReasonCode.QR_COURSE_FORBIDDEN.value
    assert ev["actor_id"] == other_teacher
    assert ev["subject_id"] == str(course_oid)


@pytest.mark.asyncio
async def test_session_course_mismatch_emits_qr_unauthorized_attempt(monkeypatch):
    db = _setup_qr_env(monkeypatch)
    course_id = str(ObjectId())
    other_course_id = str(ObjectId())
    teacher_id = str(ObjectId())
    student_id = str(ObjectId())
    token = create_qr_token(course_id, teacher_id, "sess-1", "gen-1")

    with pytest.raises(HTTPException) as exc_info:
        await qr_service.validate_qr_and_mark(
            token, student_id, expected_course=other_course_id
        )

    assert exc_info.value.status_code == 403
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    assert events[0]["event_type"] == SecurityEventType.QR_UNAUTHORIZED_ATTEMPT.value
    assert events[0]["reason_code"] == SecurityReasonCode.QR_COURSE_FORBIDDEN.value


@pytest.mark.asyncio
async def test_nonce_replay_emits_qr_replayed_attempt_with_hmac_no_raw_nonce(
    monkeypatch,
):
    db = _setup_qr_env(monkeypatch)
    _mock_session_lock(monkeypatch)
    course_oid = ObjectId()
    teacher_oid = ObjectId()
    student_oid = ObjectId()
    db._db.subjects.insert_one(
        {
            "_id": course_oid,
            "professor_ids": [teacher_oid],
            "students": [{"student_id": student_oid}],
        }
    )
    monkeypatch.setattr(qr_service, "consume_nonce", AsyncMock(return_value=False))

    token = create_qr_token(str(course_oid), str(teacher_oid), "sess-replay", "gen-1")
    claims = qr_service.decode_qr_token(token)
    raw_nonce = claims["nonce"]

    with capture_logs() as logs:
        with pytest.raises(HTTPException) as exc_info:
            await qr_service.validate_qr_and_mark(token, str(student_oid))

    assert exc_info.value.status_code == 409
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.QR_REPLAYED_ATTEMPT.value
    assert ev["reason_code"] == SecurityReasonCode.QR_NONCE_REPLAY.value
    expected_hmac = hmac_digest(f"{raw_nonce}:{student_oid}", purpose="qr_nonce")
    assert ev["metadata"]["nonce_hmac"] == expected_hmac
    assert raw_nonce not in str(ev)
    assert raw_nonce not in str(logs)


@pytest.mark.asyncio
async def test_unenrolled_student_emits_qr_unauthorized_attempt(monkeypatch):
    db = _setup_qr_env(monkeypatch)
    _mock_session_lock(monkeypatch)
    course_oid = ObjectId()
    teacher_oid = ObjectId()
    student_oid = ObjectId()
    db._db.subjects.insert_one(
        {"_id": course_oid, "professor_ids": [teacher_oid], "students": []}
    )
    token = create_qr_token(str(course_oid), str(teacher_oid), "sess-unreg", "gen-1")

    with pytest.raises(HTTPException) as exc_info:
        await qr_service.validate_qr_and_mark(token, str(student_oid))

    assert exc_info.value.status_code == 400
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    assert events[0]["event_type"] == SecurityEventType.QR_UNAUTHORIZED_ATTEMPT.value
    assert events[0]["reason_code"] == SecurityReasonCode.QR_NOT_ENROLLED.value


@pytest.mark.asyncio
async def test_actor_mismatch_uses_authenticated_actor_and_nested_route_emits_once(
    monkeypatch,
):
    db = _setup_qr_env(monkeypatch)
    auth_student = str(ObjectId())
    victim_student = str(ObjectId())

    app = FastAPI()
    app.add_middleware(CorrelationIdMiddleware)
    app.include_router(qr_attendance_router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {
        "id": auth_student,
        "role": "student",
    }
    monkeypatch.setattr(
        "app.api.routes.qr.verify_qr_device", AsyncMock(return_value=None)
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/attendance/qr-mark",
            json={
                "qr_token": "some.jwt.token",
                "student_id": victim_student,
                "location": {"lat": 12.9, "lng": 77.6},
            },
        )
        assert resp.status_code == 403

        # Separate attempt must not be collapsed into the first event.
        resp_2 = await client.post(
            "/api/attendance/qr-mark",
            json={
                "qr_token": "some.jwt.token",
                "student_id": victim_student,
                "location": {"lat": 12.9, "lng": 77.6},
            },
        )
        assert resp_2.status_code == 403

    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 2
    for ev in events:
        assert ev["event_type"] == SecurityEventType.QR_UNAUTHORIZED_ATTEMPT.value
        assert ev["reason_code"] == SecurityReasonCode.QR_ACTOR_MISMATCH.value
        assert ev["actor_id"] == auth_student
        assert ev["actor_id"] != victim_student


@pytest.mark.asyncio
async def test_audit_db_failure_preserves_intended_http_error(monkeypatch):
    _setup_qr_env(monkeypatch)
    student_id = str(ObjectId())
    mock_append = AsyncMock(side_effect=SecurityAuditError("audit db down"))

    with patch("app.services.qr_service.append_security_event", new=mock_append):
        with pytest.raises(HTTPException) as exc_info:
            await qr_service.validate_qr_and_mark("tampered.jwt.token", student_id)

    mock_append.assert_awaited_once()
    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Invalid QR token"


@pytest.mark.asyncio
async def test_denied_qr_session_emits_unauthorized_event_without_mocking_session(
    monkeypatch,
):
    db = _setup_qr_env(monkeypatch)
    course_id = str(ObjectId())
    teacher_id = str(ObjectId())
    session_id = "missing-live-qr-session"

    @asynccontextmanager
    async def _noop_lock(_sid):
        yield

    monkeypatch.setattr(qr_service.sessions, "_acquire_session_lock", _noop_lock)

    with capture_logs() as logs:
        with pytest.raises(HTTPException) as exc_info:
            await qr_service.generate_qr_for_course(
                course_id, teacher_id, session_id, "gen-1"
            )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "Inactive or mismatched QR session"
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.QR_UNAUTHORIZED_ATTEMPT.value
    assert ev["reason_code"] == SecurityReasonCode.QR_COURSE_FORBIDDEN.value
    assert ev["actor_id"] == teacher_id
    assert ev["subject_id"] == course_id
    assert ev["attendance_session_id"] == session_id
    assert _TEST_HMAC_KEY not in str(ev)
    assert _TEST_IDEMPOTENCY_KEY not in str(logs)


@pytest.mark.asyncio
async def test_qr_audit_write_timeout_is_bounded_and_non_blocking(monkeypatch, caplog):
    _setup_qr_env(monkeypatch)
    monkeypatch.setattr(qr_service, "AUDIT_WRITE_TIMEOUT_SECONDS", 0.05)
    student_id = str(ObjectId())

    async def _slow_append(*_args, **_kwargs):
        await asyncio.sleep(0.5)

    with patch(
        "app.services.qr_service.append_security_event",
        new=AsyncMock(side_effect=_slow_append),
    ):
        started = time.monotonic()
        with pytest.raises(HTTPException) as exc_info:
            await qr_service.validate_qr_and_mark("tampered.jwt.token", student_id)
        elapsed = time.monotonic() - started

    assert elapsed < 0.35
    assert exc_info.value.status_code == 400
    assert "TimeoutError" in caplog.text
