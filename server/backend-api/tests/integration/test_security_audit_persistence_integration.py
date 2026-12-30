"""MongoDB integration tests for security-event persistence & concurrency (Issue #642 Stage 2.2.1)."""

import asyncio
from datetime import datetime, timezone

import pytest

from app.db.indexes import create_indexes, reset_security_event_indexes_ready
from app.schemas.attendance_security_event import (
    SecurityActorRole,
    SecurityActorType,
    SecurityEventCategory,
    SecurityEventCreate,
    SecurityEventOutcome,
    SecurityEventType,
    SecurityReasonCode,
)
from app.services.security_audit import (
    SECURITY_EVENTS_COLLECTION,
    SecurityAuditConflictError,
    append_security_event,
)

_TEST_IDEMPOTENCY_KEY = "integration-test-stable-idem-hmac-key-32b!"


def _event(**overrides) -> SecurityEventCreate:
    data = {
        "event_type": SecurityEventType.QR_REPLAYED_ATTEMPT,
        "category": SecurityEventCategory.SECURITY_REJECTION,
        "outcome_status": SecurityEventOutcome.REJECTED,
        "reason_code": SecurityReasonCode.QR_NONCE_REPLAY,
        "source": "qr_service",
        "occurred_at": datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc),
        "actor_type": SecurityActorType.USER,
        "actor_role": SecurityActorRole.STUDENT,
        "actor_id": "507f1f77bcf86cd799439011",
        "student_id": "507f1f77bcf86cd799439011",
        "subject_id": "507f1f77bcf86cd799439012",
        "attendance_session_id": "sess-int-001",
        "idempotency_key": "nonce-replay-001",
    }
    data.update(overrides)
    return SecurityEventCreate(**data)


@pytest.mark.asyncio
async def test_mongo_security_event_indexes_and_concurrent_idempotency(db, monkeypatch):
    reset_security_event_indexes_ready()
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    await create_indexes(db)

    # 1. Verify expected indexes exist and no TTL index was created.
    indexes = await db[SECURITY_EVENTS_COLLECTION].index_information()
    assert "idx_sec_event_id_unique" in indexes
    assert indexes["idx_sec_event_id_unique"]["unique"] is True
    assert "idx_sec_source_idempotency_unique" in indexes
    assert indexes["idx_sec_source_idempotency_unique"]["unique"] is True
    assert "idx_sec_recorded_at" in indexes
    for info in indexes.values():
        assert "expireAfterSeconds" not in info

    # 2. Concurrent identical submissions against the real MongoDB unique index:
    # exactly one original insert, all others replay with the same event_id.
    results = await asyncio.gather(
        *[
            append_security_event(db, _event(), server_correlation_id=f"corr-{idx}")
            for idx in range(5)
        ]
    )
    originals = [r for r in results if not r.replayed]
    replays = [r for r in results if r.replayed]
    assert len(originals) == 1
    assert len(replays) == 4
    assert {r.event_id for r in results} == {originals[0].event_id}
    assert await db[SECURITY_EVENTS_COLLECTION].count_documents({}) == 1

    # 3. Conflicting semantic payload (changed session or event_type) raises conflict.
    with pytest.raises(SecurityAuditConflictError):
        await append_security_event(
            db,
            _event(attendance_session_id="sess-int-002"),
            server_correlation_id="corr-conflict-1",
        )
    with pytest.raises(SecurityAuditConflictError):
        await append_security_event(
            db,
            _event(
                event_type=SecurityEventType.QR_EXPIRED_ATTEMPT,
                reason_code=SecurityReasonCode.QR_EXPIRED,
            ),
            server_correlation_id="corr-conflict-2",
        )

    # 4. Same raw idempotency_key from a different source does not collide.
    other_source = await append_security_event(
        db,
        _event(source="attendance_socket_service"),
        server_correlation_id="corr-4",
    )
    assert other_source.replayed is False
    assert other_source.event_id != originals[0].event_id

    # 5. Multiple events without idempotency_key succeed under partial unique index.
    no_idem_1 = await append_security_event(db, _event(idempotency_key=None))
    no_idem_2 = await append_security_event(db, _event(idempotency_key=None))
    assert no_idem_1.event_id != no_idem_2.event_id
    assert await db[SECURITY_EVENTS_COLLECTION].count_documents({}) == 4
