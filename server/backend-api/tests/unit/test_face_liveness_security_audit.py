"""Unit tests for face & liveness security-event emission (Issue #642)."""

import asyncio
import time
from unittest.mock import AsyncMock, patch

from bson import ObjectId
import mongomock
import pytest
from structlog.testing import capture_logs

from app.db.indexes import reset_security_event_indexes_ready
from app.schemas.attendance_security_event import (
    ConfidenceBucket,
    SecurityActorRole,
    SecurityEventCategory,
    SecurityEventOutcome,
    SecurityEventType,
    SecurityReasonCode,
    VerificationMethod,
)
from app.services import security_audit
from app.services.security_audit import (
    SECURITY_EVENTS_COLLECTION,
    SecurityAuditError,
    emit_face_liveness_security_event,
)

_TEST_IDEMPOTENCY_KEY = "face-test-stable-idem-hmac-key-32bytes!"
_TEST_HMAC_KEY = "face-test-pseudonym-hmac-key-32bytes!!"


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
async def test_liveness_spoof_emits_security_rejection_without_biometric_data():
    db = _FakeDB()
    teacher_id = str(ObjectId())
    subject_id = str(ObjectId())

    with capture_logs() as logs:
        await emit_face_liveness_security_event(
            db,
            event_type=SecurityEventType.LIVENESS_VERIFICATION_REJECTED,
            reason_code=SecurityReasonCode.LIVENESS_SPOOF_DETECTED,
            source="attendance_mark",
            actor_id=teacher_id,
            actor_role=SecurityActorRole.TEACHER,
            subject_id=subject_id,
            liveness_passed=False,
        )

    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.LIVENESS_VERIFICATION_REJECTED.value
    assert ev["category"] == SecurityEventCategory.SECURITY_REJECTION.value
    assert ev["outcome_status"] == SecurityEventOutcome.REJECTED.value
    assert ev["reason_code"] == SecurityReasonCode.LIVENESS_SPOOF_DETECTED.value
    assert ev["actor_id"] == teacher_id
    assert ev["subject_id"] == subject_id
    assert ev["metadata"]["verification_method"] == VerificationMethod.FACE.value
    assert ev["metadata"]["liveness_passed"] is False
    assert _TEST_HMAC_KEY not in str(ev)
    assert _TEST_IDEMPOTENCY_KEY not in str(logs)


@pytest.mark.asyncio
async def test_face_mismatch_emits_rejected_outcome_with_confidence_bucket():
    db = _FakeDB()
    teacher_id = str(ObjectId())
    subject_id = str(ObjectId())

    await emit_face_liveness_security_event(
        db,
        event_type=SecurityEventType.FACE_VERIFICATION_REJECTED,
        reason_code=SecurityReasonCode.FACE_MISMATCH,
        source="attendance_socket",
        actor_id=teacher_id,
        actor_role=SecurityActorRole.TEACHER,
        subject_id=subject_id,
        attendance_session_id="sess-face-1",
        liveness_passed=True,
        confidence_bucket=ConfidenceBucket.UNKNOWN,
    )

    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.FACE_VERIFICATION_REJECTED.value
    assert ev["category"] == SecurityEventCategory.SECURITY_REJECTION.value
    assert ev["reason_code"] == SecurityReasonCode.FACE_MISMATCH.value
    assert ev["attendance_session_id"] == "sess-face-1"
    assert ev["metadata"]["confidence_bucket"] == ConfidenceBucket.UNKNOWN.value
    assert ev["metadata"]["liveness_passed"] is True


@pytest.mark.asyncio
async def test_face_liveness_audit_failure_is_non_blocking():
    db = _FakeDB()
    with (
        patch(
            "app.services.security_audit.append_security_event",
            new=AsyncMock(side_effect=SecurityAuditError("audit store down")),
        ),
        capture_logs() as logs,
    ):
        await emit_face_liveness_security_event(
            db,
            event_type=SecurityEventType.LIVENESS_VERIFICATION_REJECTED,
            reason_code=SecurityReasonCode.LIVENESS_SPOOF_DETECTED,
            source="attendance_ws",
            liveness_passed=False,
        )

    assert any(
        entry.get("event") == "face_liveness_security_audit_failed" for entry in logs
    )


@pytest.mark.asyncio
async def test_face_liveness_audit_timeout_is_bounded(monkeypatch):
    db = _FakeDB()
    monkeypatch.setattr(security_audit, "AUDIT_WRITE_TIMEOUT_SECONDS", 0.05)

    async def _slow_append(*_args, **_kwargs):
        await asyncio.sleep(0.5)

    with (
        patch(
            "app.services.security_audit.append_security_event",
            new=AsyncMock(side_effect=_slow_append),
        ),
        capture_logs() as logs,
    ):
        started = time.monotonic()
        await emit_face_liveness_security_event(
            db,
            event_type=SecurityEventType.LIVENESS_VERIFICATION_REJECTED,
            reason_code=SecurityReasonCode.LIVENESS_SPOOF_DETECTED,
            source="attendance_ws",
            liveness_passed=False,
        )
        elapsed = time.monotonic() - started

    assert elapsed < 0.35
    assert any(
        entry.get("event") == "face_liveness_security_audit_failed"
        and entry.get("error_type") == "TimeoutError"
        for entry in logs
    )
