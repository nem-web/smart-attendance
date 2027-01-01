"""Unit tests for QR technical-fallback security-event auditing (Issue #642)."""

import asyncio
from contextlib import asynccontextmanager
import time
from unittest.mock import AsyncMock, MagicMock, patch

from bson import ObjectId
import mongomock
import pytest

from app.db.indexes import reset_security_event_indexes_ready
from app.schemas.attendance_security_event import (
    SecurityEventCategory,
    SecurityEventOutcome,
    SecurityEventType,
    SecurityReasonCode,
)
from app.services import attendance_socket_service as sock_svc
from app.services import qr_fallback, qr_service, security_audit
from app.services.attendance_ledger import mark_id
from app.services.security_audit import SECURITY_EVENTS_COLLECTION, SecurityAuditError
from app.utils.qr_token import create_qr_token
from app.utils.school_time import school_today

_TEST_IDEMPOTENCY_KEY = "fallback-test-stable-idem-hmac-key-32b!"
_TEST_HMAC_KEY = "fallback-test-pseudonym-hmac-key-32bytes!"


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


@pytest.mark.asyncio
async def test_open_qr_fallback_emits_initiated_on_technical_failure(monkeypatch):
    db = _FakeDB()
    monkeypatch.setattr(sock_svc, "db", db)

    @asynccontextmanager
    async def _noop_lock(_sid):
        yield

    monkeypatch.setattr(sock_svc, "_acquire_session_lock", _noop_lock)
    teacher_id = str(ObjectId())
    subject_id = str(ObjectId())
    sid = "sock-1"
    session_id = "sess-fb-open"
    policy = qr_fallback.new_policy()
    qr_fallback.set_enabled(policy, True)
    policy["failure"] = qr_fallback.ML_TIMEOUT
    room = {
        "mode": qr_fallback.MODE_FACE,
        "subjectId": subject_id,
        "teacher_id": teacher_id,
        "generation": "gen-1",
        "fallback": policy,
    }
    monkeypatch.setitem(
        sock_svc._socket_users, sid, {"user_id": teacher_id, "role": "teacher"}
    )
    monkeypatch.setitem(sock_svc.session_locations, session_id, room)
    monkeypatch.setitem(sock_svc._session_generations, session_id, "gen-1")

    resp = await sock_svc.handle_open_qr_fallback(
        sid, {"sessionId": session_id, "generation": "gen-1"}
    )
    assert resp["ok"] is True
    assert resp["reason"] == qr_fallback.ML_TIMEOUT

    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.FALLBACK_INITIATED.value
    assert ev["category"] == SecurityEventCategory.ADMINISTRATIVE_DECISION.value
    assert ev["outcome_status"] == SecurityEventOutcome.ATTEMPTED.value
    assert ev["reason_code"] == SecurityReasonCode.FALLBACK_INITIATED.value
    assert ev["actor_id"] == teacher_id
    assert ev["subject_id"] == subject_id
    assert ev["attendance_session_id"] == session_id
    assert ev["metadata"]["fallback_method"] == "qr_fallback"


@pytest.mark.asyncio
async def test_open_qr_fallback_rejected_emits_fallback_rejected(monkeypatch):
    db = _FakeDB()
    monkeypatch.setattr(sock_svc, "db", db)

    @asynccontextmanager
    async def _noop_lock(_sid):
        yield

    monkeypatch.setattr(sock_svc, "_acquire_session_lock", _noop_lock)
    teacher_id = str(ObjectId())
    subject_id = str(ObjectId())
    sid = "sock-2"
    session_id = "sess-fb-reject"
    policy = qr_fallback.new_policy()
    qr_fallback.set_enabled(policy, True)
    room = {
        "mode": qr_fallback.MODE_FACE,
        "subjectId": subject_id,
        "teacher_id": teacher_id,
        "generation": "gen-1",
        "fallback": policy,
    }
    monkeypatch.setitem(
        sock_svc._socket_users, sid, {"user_id": teacher_id, "role": "teacher"}
    )
    monkeypatch.setitem(sock_svc.session_locations, session_id, room)
    monkeypatch.setitem(sock_svc._session_generations, session_id, "gen-1")

    with patch(
        "app.services.ml_client.ml_client.readiness_failure",
        new=AsyncMock(return_value=None),
    ):
        resp = await sock_svc.handle_open_qr_fallback(
            sid, {"sessionId": session_id, "generation": "gen-1"}
        )

    assert resp["ok"] is False
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.FALLBACK_REJECTED.value
    assert ev["category"] == SecurityEventCategory.SECURITY_REJECTION.value
    assert ev["outcome_status"] == SecurityEventOutcome.REJECTED.value
    assert ev["reason_code"] == SecurityReasonCode.FALLBACK_REJECTED.value


@pytest.mark.asyncio
async def test_fallback_checkin_emits_accepted_only_after_persistence(monkeypatch):
    db = _FakeDB()
    monkeypatch.setattr(qr_service, "db", db)
    monkeypatch.setattr(qr_service, "qr_attendance_col", db["qr_attendance"])
    monkeypatch.setattr(qr_service, "ensure_qr_attendance_indexes", AsyncMock())
    monkeypatch.setattr(qr_service, "consume_nonce", AsyncMock(return_value=True))
    monkeypatch.setattr(qr_service, "release_nonce", AsyncMock())
    monkeypatch.setattr(qr_service, "notify_scan", AsyncMock())

    @asynccontextmanager
    async def _noop_lock(_sid):
        yield

    monkeypatch.setattr(qr_service.sessions, "_acquire_session_lock", _noop_lock)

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

    policy = qr_fallback.new_policy()
    qr_fallback.set_enabled(policy, True)
    policy["failure"] = qr_fallback.ML_UNAVAILABLE
    qr_fallback.open_fallback(policy)
    live_room = {
        "mode": qr_fallback.MODE_FACE,
        "fallback": policy,
        "lat": 12.9,
        "lon": 77.6,
    }
    monkeypatch.setattr(
        qr_service.sessions,
        "require_qr_session",
        MagicMock(return_value=live_room),
    )

    token = create_qr_token(str(course_oid), str(teacher_oid), "sess-fb-acc", "gen-1")

    # If record_marks fails, FALLBACK_ACCEPTED must NOT be emitted.
    monkeypatch.setattr(
        qr_service,
        "record_marks",
        AsyncMock(side_effect=RuntimeError("ledger failed")),
    )
    with pytest.raises(RuntimeError, match="ledger failed"):
        await qr_service.validate_qr_and_mark(token, str(student_oid))
    assert db._db[SECURITY_EVENTS_COLLECTION].count_documents({}) == 0

    # When record_marks succeeds, FALLBACK_ACCEPTED is emitted as administrative_decision.
    monkeypatch.setattr(qr_service, "record_marks", AsyncMock())
    rec = await qr_service.validate_qr_and_mark(token, str(student_oid))
    assert rec["method"] == "qr_fallback"

    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.FALLBACK_ACCEPTED.value
    assert ev["category"] == SecurityEventCategory.ADMINISTRATIVE_DECISION.value
    assert ev["outcome_status"] == SecurityEventOutcome.SUCCEEDED.value
    assert ev["reason_code"] == SecurityReasonCode.FALLBACK_ACCEPTED.value
    assert ev["student_id"] == str(student_oid)
    assert ev["attendance_id"] == mark_id(
        course_oid, student_oid, school_today().isoformat()
    )
    assert ev["metadata"]["fallback_method"] == "qr_fallback"


@pytest.mark.asyncio
async def test_fallback_audit_failure_is_non_blocking(monkeypatch):
    db = _FakeDB()
    monkeypatch.setattr(sock_svc, "db", db)

    @asynccontextmanager
    async def _noop_lock(_sid):
        yield

    monkeypatch.setattr(sock_svc, "_acquire_session_lock", _noop_lock)
    teacher_id = str(ObjectId())
    sid = "sock-3"
    session_id = "sess-fb-nonblock"
    policy = qr_fallback.new_policy()
    qr_fallback.set_enabled(policy, True)
    policy["failure"] = qr_fallback.ML_ERROR
    room = {
        "mode": qr_fallback.MODE_FACE,
        "subjectId": str(ObjectId()),
        "teacher_id": teacher_id,
        "generation": "gen-1",
        "fallback": policy,
    }
    monkeypatch.setitem(
        sock_svc._socket_users, sid, {"user_id": teacher_id, "role": "teacher"}
    )
    monkeypatch.setitem(sock_svc.session_locations, session_id, room)
    monkeypatch.setitem(sock_svc._session_generations, session_id, "gen-1")

    with patch(
        "app.services.security_audit.append_security_event",
        new=AsyncMock(side_effect=SecurityAuditError("audit db down")),
    ):
        resp = await sock_svc.handle_open_qr_fallback(
            sid, {"sessionId": session_id, "generation": "gen-1"}
        )

    assert resp["ok"] is True


@pytest.mark.asyncio
async def test_fallback_audit_timeout_is_bounded_and_non_blocking(monkeypatch):
    db = _FakeDB()
    monkeypatch.setattr(sock_svc, "db", db)
    monkeypatch.setattr(security_audit, "AUDIT_WRITE_TIMEOUT_SECONDS", 0.05)

    @asynccontextmanager
    async def _noop_lock(_sid):
        yield

    monkeypatch.setattr(sock_svc, "_acquire_session_lock", _noop_lock)
    teacher_id = str(ObjectId())
    sid = "sock-4"
    session_id = "sess-fb-timeout"
    policy = qr_fallback.new_policy()
    qr_fallback.set_enabled(policy, True)
    policy["failure"] = qr_fallback.ML_TIMEOUT
    room = {
        "mode": qr_fallback.MODE_FACE,
        "subjectId": str(ObjectId()),
        "teacher_id": teacher_id,
        "generation": "gen-1",
        "fallback": policy,
    }
    monkeypatch.setitem(
        sock_svc._socket_users, sid, {"user_id": teacher_id, "role": "teacher"}
    )
    monkeypatch.setitem(sock_svc.session_locations, session_id, room)
    monkeypatch.setitem(sock_svc._session_generations, session_id, "gen-1")

    async def _slow_append(*_args, **_kwargs):
        await asyncio.sleep(0.5)

    with patch(
        "app.services.security_audit.append_security_event",
        new=AsyncMock(side_effect=_slow_append),
    ):
        started = time.monotonic()
        resp = await sock_svc.handle_open_qr_fallback(
            sid, {"sessionId": session_id, "generation": "gen-1"}
        )
        elapsed = time.monotonic() - started

    assert elapsed < 0.35
    assert resp["ok"] is True
