"""Unit tests for attendance security-event persistence (Issue #642 Stage 2.2.3)."""

import asyncio
from datetime import datetime, timedelta, timezone
import gc
import hashlib
import hmac
import inspect
import json
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
import pytest
from pymongo.errors import DuplicateKeyError, PyMongoError
import structlog
from structlog.testing import capture_logs

from app.db.indexes import (
    create_indexes,
    is_security_event_indexes_ready,
    reset_security_event_indexes_ready,
)
from app.middleware.correlation import (
    CorrelationIdMiddleware,
    get_security_correlation_id,
)
from app.schemas.attendance_security_event import (
    SecurityActorRole,
    SecurityActorType,
    SecurityEventCategory,
    SecurityEventCreate,
    SecurityEventOutcome,
    SecurityEventType,
    SecurityReasonCode,
)
from app.services.ml_client import MLClient
from app.services.security_audit import (
    SECURITY_EVENTS_COLLECTION,
    STABLE_IDEMPOTENCY_KEY_VERSION,
    SecurityAuditConfigError,
    SecurityAuditConflictError,
    SecurityAuditError,
    append_security_event,
    compute_idempotency_fingerprint,
    hmac_digest,
)

_TEST_IDEMPOTENCY_KEY = "unit-test-stable-idempotency-hmac-key-32b!"
_TEST_HMAC_KEY = "unit-test-security-audit-hmac-key-32bytes!"
_TEST_HMAC_KEY_V2 = "unit-test-security-audit-hmac-key-v2-32b!!"


@pytest.fixture(autouse=True)
def _clear_index_readiness():
    reset_security_event_indexes_ready()
    yield
    reset_security_event_indexes_ready()


def _sample_event(**overrides) -> SecurityEventCreate:
    data = {
        "event_type": SecurityEventType.QR_EXPIRED_ATTEMPT,
        "category": SecurityEventCategory.SECURITY_REJECTION,
        "outcome_status": SecurityEventOutcome.REJECTED,
        "reason_code": SecurityReasonCode.QR_EXPIRED,
        "source": "qr_service",
        "actor_type": SecurityActorType.USER,
        "actor_role": SecurityActorRole.STUDENT,
        "actor_id": "507f1f77bcf86cd799439011",
        "student_id": "507f1f77bcf86cd799439011",
        "subject_id": "507f1f77bcf86cd799439012",
        "attendance_session_id": "sess-unit-001",
        "correlation_id": "caller-spoofed-corr",
        "idempotency_key": "test-idem-key-001",
    }
    data.update(overrides)
    return SecurityEventCreate(**data)


class _FakeInsertResult:
    def __init__(self, inserted_id="obj-1"):
        self.inserted_id = inserted_id


def _valid_index_info() -> dict:
    return {
        "_id_": {"v": 2, "key": [("_id", 1)]},
        "idx_sec_event_id_unique": {
            "v": 2,
            "unique": True,
            "key": [("event_id", 1)],
        },
        "idx_sec_source_idempotency_unique": {
            "v": 2,
            "unique": True,
            "key": [("source", 1), ("idempotency_fingerprint", 1)],
            "partialFilterExpression": {"idempotency_fingerprint": {"$type": "string"}},
        },
    }


class _InMemorySecurityCollection:
    def __init__(self, *, index_info=None):
        self.docs: list[dict] = []
        self._index_info = _valid_index_info() if index_info is None else index_info

    async def index_information(self):
        return self._index_info

    async def insert_one(self, doc: dict):
        for existing in self.docs:
            if existing["event_id"] == doc["event_id"]:
                raise DuplicateKeyError(
                    "duplicate event_id",
                    details={"keyPattern": {"event_id": 1}},
                )
            if (
                "idempotency_fingerprint" in doc
                and existing.get("source") == doc.get("source")
                and existing.get("idempotency_fingerprint")
                == doc.get("idempotency_fingerprint")
            ):
                raise DuplicateKeyError(
                    "duplicate idempotency_fingerprint",
                    details={
                        "keyPattern": {
                            "source": 1,
                            "idempotency_fingerprint": 1,
                        }
                    },
                )
        self.docs.append(dict(doc))
        return _FakeInsertResult()

    async def find_one(self, query: dict):
        for doc in self.docs:
            matched = True
            for k, v in query.items():
                if isinstance(v, dict) and "$in" in v:
                    if doc.get(k) not in v["$in"]:
                        matched = False
                        break
                elif doc.get(k) != v:
                    matched = False
                    break
            if matched:
                return dict(doc)
        return None


class _FakeDB:
    def __init__(self, collection=None):
        self.attendance_security_events = collection or _InMemorySecurityCollection()

    def __getitem__(self, name: str):
        if name == SECURITY_EVENTS_COLLECTION:
            return self.attendance_security_events
        raise KeyError(name)


def _fake_db(collection=None):
    db = _FakeDB(collection)
    return db, db.attendance_security_events


def test_append_signature_disallows_caller_hmac_override():
    sig = inspect.signature(append_security_event)
    assert "hmac_key" not in sig.parameters
    assert "key_version" not in sig.parameters


def test_stable_idempotency_key_requires_configured_strong_key(monkeypatch):
    monkeypatch.delenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", raising=False)
    with patch(
        "app.services.security_audit.config.SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", ""
    ):
        with pytest.raises(SecurityAuditConfigError):
            compute_idempotency_fingerprint(
                source="qr_service", raw_idempotency_key="k1"
            )

    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", "too-short")
    with pytest.raises(SecurityAuditConfigError):
        compute_idempotency_fingerprint(source="qr_service", raw_idempotency_key="k1")


def test_pseudonymization_hmac_requires_configured_strong_key(monkeypatch):
    monkeypatch.delenv("SECURITY_AUDIT_HMAC_KEY", raising=False)
    with patch("app.services.security_audit.config.SECURITY_AUDIT_HMAC_KEY", ""):
        with pytest.raises(SecurityAuditConfigError):
            hmac_digest("sensitive-token", purpose="auth_session")

    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY", "too-short")
    with pytest.raises(SecurityAuditConfigError):
        hmac_digest("sensitive-token", purpose="auth_session")


def test_hmac_digest_is_deterministic_and_domain_separated(monkeypatch):
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY", _TEST_HMAC_KEY)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY_VERSION", "v1")

    d1 = hmac_digest("token-abc", purpose="auth_session")
    d2 = hmac_digest("token-abc", purpose="auth_session")
    d_other_purpose = hmac_digest("token-abc", purpose="device_credential")
    d_other_ver = hmac_digest("token-abc", purpose="auth_session", key_version="v2")

    assert d1 == d2
    assert len(d1) == 64
    assert d1 != d_other_purpose
    assert d1 != d_other_ver


def test_stable_idempotency_fingerprint_properties(monkeypatch):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY", _TEST_HMAC_KEY)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY_VERSION", "v1")

    fp_v1_a, ver_a = compute_idempotency_fingerprint(
        source="qr_service", raw_idempotency_key="x"
    )
    fp_v1_b, _ = compute_idempotency_fingerprint(
        source="qr_service", raw_idempotency_key="x"
    )

    # Changing pseudonymization key/version must NOT change the stable fingerprint.
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY", _TEST_HMAC_KEY_V2)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY_VERSION", "v2")
    fp_v2, ver_v2 = compute_idempotency_fingerprint(
        source="qr_service", raw_idempotency_key="x"
    )

    fp_other_source, _ = compute_idempotency_fingerprint(
        source="svc_b", raw_idempotency_key="x"
    )
    fp_other_key, _ = compute_idempotency_fingerprint(
        source="qr_service", raw_idempotency_key="other"
    )
    # Delimiter collision test: ("a:b", "c") vs ("a", "b:c") must not collide.
    fp_delim_1, _ = compute_idempotency_fingerprint(
        source="a:b", raw_idempotency_key="c"
    )
    fp_delim_2, _ = compute_idempotency_fingerprint(
        source="a", raw_idempotency_key="b:c"
    )

    assert ver_a == STABLE_IDEMPOTENCY_KEY_VERSION
    assert ver_v2 == STABLE_IDEMPOTENCY_KEY_VERSION
    assert fp_v1_a == fp_v1_b == fp_v2
    assert len(fp_v1_a) == 64
    assert fp_v1_a != fp_other_source
    assert fp_v1_a != fp_other_key
    assert fp_delim_1 != fp_delim_2


@pytest.mark.asyncio
async def test_append_preserves_occurred_at_generates_recorded_at_and_hides_secrets(
    monkeypatch,
):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    monkeypatch.delenv("SECURITY_AUDIT_HMAC_PREVIOUS_KEYS", raising=False)
    db, col = _fake_db()
    caller_past = datetime(2020, 1, 1, 12, 0, tzinfo=timezone.utc)
    payload = _sample_event(occurred_at=caller_past)

    before = datetime.now(timezone.utc) - timedelta(seconds=1)
    with capture_logs() as logs:
        result = await append_security_event(db, payload)
    after = datetime.now(timezone.utc) + timedelta(seconds=1)

    assert result.replayed is False
    assert uuid.UUID(result.event_id).version == 4
    assert result.occurred_at == caller_past
    assert before <= result.recorded_at <= after
    assert result.idempotency_key_version == STABLE_IDEMPOTENCY_KEY_VERSION
    assert result.correlation_id != "caller-spoofed-corr"
    assert uuid.UUID(result.correlation_id).version == 4
    assert len(col.docs) == 1

    stored = col.docs[0]
    assert stored["occurred_at"] == caller_past
    assert stored["recorded_at"] == result.recorded_at
    assert "idempotency_key" not in stored
    assert "test-idem-key-001" not in str(stored)
    assert _TEST_IDEMPOTENCY_KEY not in str(stored)
    assert "test-idem-key-001" not in str(logs)
    assert _TEST_IDEMPOTENCY_KEY not in str(logs)


@pytest.mark.asyncio
async def test_append_fallback_occurred_at_when_omitted(monkeypatch):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    db, _ = _fake_db()
    result = await append_security_event(db, _sample_event(occurred_at=None))
    assert result.occurred_at == result.recorded_at


@pytest.mark.asyncio
async def test_omitted_timestamp_replay_succeeds_across_advancing_server_clock(
    monkeypatch,
):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    db, col = _fake_db()
    t1 = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 31, 10, 5, 0, tzinfo=timezone.utc)

    with patch("app.services.security_audit._utc_now", side_effect=[t1, t2]):
        first = await append_security_event(db, _sample_event(occurred_at=None))
        replay = await append_security_event(db, _sample_event(occurred_at=None))

    assert first.replayed is False
    assert first.occurred_at == t1
    assert first.recorded_at == t1
    assert replay.replayed is True
    assert replay.event_id == first.event_id
    assert replay.occurred_at == t1
    assert replay.recorded_at == t1
    assert len(col.docs) == 1


@pytest.mark.asyncio
async def test_omitted_timestamp_changed_semantic_payload_still_conflicts(
    monkeypatch,
):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    db, col = _fake_db()
    t1 = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 31, 10, 5, 0, tzinfo=timezone.utc)

    with patch("app.services.security_audit._utc_now", side_effect=[t1, t2]):
        await append_security_event(
            db, _sample_event(occurred_at=None, attendance_session_id="sess-1")
        )
        with pytest.raises(SecurityAuditConflictError):
            await append_security_event(
                db, _sample_event(occurred_at=None, attendance_session_id="sess-2")
            )

    assert len(col.docs) == 1


@pytest.mark.asyncio
async def test_concurrent_duplicate_insert_with_omitted_timestamp_replays_winner(
    monkeypatch,
):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    col = _InMemorySecurityCollection()
    db, _ = _fake_db(col)
    t_winner = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
    t_loser = datetime(2026, 12, 31, 10, 0, 2, tzinfo=timezone.utc)

    # Winner inserts first; simulate BSON naive datetime round-trip on stored doc.
    with patch("app.services.security_audit._utc_now", return_value=t_winner):
        winner = await append_security_event(db, _sample_event(occurred_at=None))

    col.docs[0]["occurred_at"] = t_winner.replace(tzinfo=None)
    col.docs[0]["recorded_at"] = t_winner.replace(tzinfo=None)

    with patch("app.services.security_audit._utc_now", return_value=t_loser):
        loser = await append_security_event(db, _sample_event(occurred_at=None))

    assert loser.replayed is True
    assert loser.event_id == winner.event_id
    assert loser.occurred_at == t_winner
    assert loser.recorded_at == t_winner
    assert len(col.docs) == 1


@pytest.mark.asyncio
async def test_explicit_timestamp_change_raises_conflict(monkeypatch):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    db, col = _fake_db()
    t1 = datetime(2026, 12, 31, 9, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 31, 9, 1, 0, tzinfo=timezone.utc)

    await append_security_event(db, _sample_event(occurred_at=t1))
    with pytest.raises(SecurityAuditConflictError):
        await append_security_event(db, _sample_event(occurred_at=t2))

    assert len(col.docs) == 1


@pytest.mark.asyncio
async def test_idempotency_replay_and_conflicts_including_event_type_change(
    monkeypatch,
):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    db, col = _fake_db()
    occurred = datetime(2026, 12, 30, 9, 0, tzinfo=timezone.utc)

    with capture_logs() as logs:
        first = await append_security_event(
            db,
            _sample_event(occurred_at=occurred),
            server_correlation_id="srv-corr-1",
        )
        replay = await append_security_event(
            db,
            _sample_event(occurred_at=occurred),
            server_correlation_id="srv-corr-2",
        )
        assert first.replayed is False
        assert replay.replayed is True
        assert replay.event_id == first.event_id
        assert replay.occurred_at == occurred
        assert len(col.docs) == 1

        # Same producer + same key + changed session -> conflict.
        with pytest.raises(SecurityAuditConflictError):
            await append_security_event(
                db,
                _sample_event(occurred_at=occurred, attendance_session_id="sess-B"),
            )

        # Same producer + same key + changed event_type -> conflict.
        with pytest.raises(SecurityAuditConflictError):
            await append_security_event(
                db,
                _sample_event(
                    occurred_at=occurred,
                    event_type=SecurityEventType.QR_REPLAYED_ATTEMPT,
                    reason_code=SecurityReasonCode.QR_NONCE_REPLAY,
                ),
            )

        # Different producer + same raw key -> independent event.
        other_source = await append_security_event(
            db,
            _sample_event(source="attendance_socket_service", occurred_at=occurred),
        )
        assert other_source.replayed is False
        assert other_source.event_id != first.event_id
        assert len(col.docs) == 2

    assert "test-idem-key-001" not in str(logs)
    assert _TEST_IDEMPOTENCY_KEY not in str(logs)


@pytest.mark.asyncio
async def test_historical_fingerprint_replay_and_conflict_for_legacy_formats(
    monkeypatch,
):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    monkeypatch.setenv(
        "SECURITY_AUDIT_HMAC_PREVIOUS_KEYS",
        json.dumps({"v1": _TEST_HMAC_KEY}),
    )
    db, col = _fake_db()
    occurred = datetime(2026, 12, 30, 9, 30, tzinfo=timezone.utc)
    payload = _sample_event(occurred_at=occurred)

    # Seed a Stage 2.2.1 canonical legacy record directly.
    canonical_input = json.dumps(
        {"source": payload.source, "idempotency_key": payload.idempotency_key},
        sort_keys=True,
        separators=(",", ":"),
    )
    legacy_fp_221 = hmac.new(
        _TEST_HMAC_KEY.encode("utf-8"),
        f"v1:idempotency:{canonical_input}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    from app.services.security_audit import compute_semantic_fingerprint
    from app.schemas.attendance_security_event import normalize_security_event

    norm = normalize_security_event(payload, recorded_at=occurred)
    sem_fp = compute_semantic_fingerprint(norm)
    col.docs.append(
        {
            **norm.to_mongo_doc(),
            "event_id": "legacy-evt-221",
            "idempotency_fingerprint": legacy_fp_221,
            "idempotency_key_version": "v1",
            "semantic_fingerprint": sem_fp,
        }
    )

    replay = await append_security_event(db, payload)
    assert replay.replayed is True
    assert replay.event_id == "legacy-evt-221"
    assert replay.idempotency_key_version == "v1"
    assert len(col.docs) == 1

    with pytest.raises(SecurityAuditConflictError):
        await append_security_event(
            db,
            _sample_event(occurred_at=occurred, attendance_session_id="sess-changed"),
        )

    # Seed a Stage 2.2 legacy record (with event_type in HMAC input).
    col.docs.clear()
    legacy_fp_22 = hmac.new(
        _TEST_HMAC_KEY.encode("utf-8"),
        f"v1:idempotency:{payload.source}:{payload.event_type.value}:{payload.idempotency_key}".encode(
            "utf-8"
        ),
        hashlib.sha256,
    ).hexdigest()
    col.docs.append(
        {
            **norm.to_mongo_doc(),
            "event_id": "legacy-evt-22",
            "idempotency_fingerprint": legacy_fp_22,
            "idempotency_key_version": "v1",
            "semantic_fingerprint": sem_fp,
        }
    )

    replay_22 = await append_security_event(db, payload)
    assert replay_22.replayed is True
    assert replay_22.event_id == "legacy-evt-22"

    # Reusing the same source + key with a DIFFERENT event_type against a Stage 2.2
    # historical record must still detect the record and raise SecurityAuditConflictError.
    with pytest.raises(SecurityAuditConflictError):
        await append_security_event(
            db,
            _sample_event(
                occurred_at=occurred,
                event_type=SecurityEventType.QR_REPLAYED_ATTEMPT,
                reason_code=SecurityReasonCode.QR_NONCE_REPLAY,
            ),
        )
    assert len(col.docs) == 1


@pytest.mark.asyncio
async def test_two_workers_with_different_pseudonymization_versions_prevent_duplicate_race(
    monkeypatch,
):
    """Regression test: two workers using different pseudonymization key versions
    (v1 vs v2) share the same stable idempotency key, so concurrent writes hit the
    unique index and produce exactly one stored document.
    """
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    monkeypatch.delenv("SECURITY_AUDIT_HMAC_PREVIOUS_KEYS", raising=False)
    col = _InMemorySecurityCollection()
    db, _ = _fake_db(col)
    occurred = datetime(2026, 12, 30, 11, 0, tzinfo=timezone.utc)

    # Worker A uses pseudonymization v1; Worker B uses pseudonymization v2.
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY", _TEST_HMAC_KEY)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY_VERSION", "v1")
    res_a = await append_security_event(
        db, _sample_event(occurred_at=occurred), server_correlation_id="worker-a"
    )

    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY", _TEST_HMAC_KEY_V2)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY_VERSION", "v2")
    res_b = await append_security_event(
        db, _sample_event(occurred_at=occurred), server_correlation_id="worker-b"
    )

    assert res_a.replayed is False
    assert res_b.replayed is True
    assert res_b.event_id == res_a.event_id
    assert len(col.docs) == 1

    # Also verify concurrent asyncio.gather under the stable scheme.
    col.docs.clear()
    results = await asyncio.gather(
        *[
            append_security_event(
                db,
                _sample_event(occurred_at=occurred),
                server_correlation_id=f"worker-{i}",
            )
            for i in range(5)
        ]
    )
    assert sum(1 for r in results if not r.replayed) == 1
    assert sum(1 for r in results if r.replayed) == 4
    assert len({r.event_id for r in results}) == 1
    assert len(col.docs) == 1


@pytest.mark.asyncio
async def test_index_readiness_lifecycle_weakref_and_fail_closed_behavior(monkeypatch):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)

    # 1. Missing required unique index prevents append; no document inserted.
    col_missing = _InMemorySecurityCollection(
        index_info={"_id_": {"v": 2, "key": [("_id", 1)]}}
    )
    db_missing, _ = _fake_db(col_missing)
    with pytest.raises(SecurityAuditError, match="not verified ready"):
        await append_security_event(db_missing, _sample_event())
    assert len(col_missing.docs) == 0

    # 2. Incorrectly defined unique index (non-unique) prevents append.
    bad_spec = _valid_index_info()
    bad_spec["idx_sec_source_idempotency_unique"]["unique"] = False
    col_bad = _InMemorySecurityCollection(index_info=bad_spec)
    db_bad, _ = _fake_db(col_bad)
    with pytest.raises(SecurityAuditError, match="not verified ready"):
        await append_security_event(db_bad, _sample_event())
    assert len(col_bad.docs) == 0

    # 3. Successful create_indexes + verification marks db ready; new handle starts unready.
    mock_db = MagicMock()
    for attr in (
        "attendance_device_credentials",
        "attendance_device_audit",
        "users",
        "students",
        "subjects",
        "attendance",
        "qr_attendance",
        "attendance_logs",
        "attendance_daily_summary",
    ):
        sub = MagicMock()
        sub.create_index = AsyncMock()
        setattr(mock_db, attr, sub)

    mock_db.attendance_security_events = MagicMock()
    mock_db.attendance_security_events.create_index = AsyncMock()
    mock_db.attendance_security_events.index_information = AsyncMock(
        return_value=_valid_index_info()
    )
    mock_db.attendance_security_events.insert_one = AsyncMock(
        return_value=_FakeInsertResult()
    )
    mock_db.__getitem__ = MagicMock(return_value=mock_db.attendance_security_events)

    await create_indexes(mock_db)
    assert is_security_event_indexes_ready(mock_db) is True

    other_db = MagicMock()
    assert is_security_event_indexes_ready(other_db) is False

    # WeakSet automatically drops readiness when handle is garbage-collected.
    reset_security_event_indexes_ready()

    async def _register_ephemeral_db() -> None:
        ephemeral_db, _ = _fake_db()
        from app.db.indexes import verify_security_event_indexes

        await verify_security_event_indexes(ephemeral_db)
        assert is_security_event_indexes_ready(ephemeral_db) is True

    await _register_ephemeral_db()
    gc.collect()
    from app.db.indexes import _READY_SECURITY_EVENT_DBS

    assert len(_READY_SECURITY_EVENT_DBS) == 0

    # 4. Index creation failure leaves db unready and prevents append.
    failing_db = MagicMock()
    failing_db.attendance_device_credentials = MagicMock()
    failing_db.attendance_device_credentials.create_index = AsyncMock()
    failing_db.attendance_device_audit = MagicMock()
    failing_db.attendance_device_audit.create_index = AsyncMock()
    failing_db.attendance_security_events = MagicMock()
    failing_db.attendance_security_events.create_index = AsyncMock(
        side_effect=RuntimeError("index build failed")
    )
    failing_db.attendance_security_events.index_information = AsyncMock(return_value={})
    failing_db.attendance_security_events.insert_one = AsyncMock()
    failing_db.__getitem__ = MagicMock(
        return_value=failing_db.attendance_security_events
    )

    with pytest.raises(RuntimeError, match="index build failed"):
        await create_indexes(failing_db)
    assert is_security_event_indexes_ready(failing_db) is False
    with pytest.raises(SecurityAuditError):
        await append_security_event(failing_db, _sample_event(idempotency_key=None))
    failing_db.attendance_security_events.insert_one.assert_not_called()


@pytest.mark.asyncio
async def test_duplicate_key_classification_for_event_id_and_unknown_collisions(
    monkeypatch,
):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    occurred = datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)

    col = _InMemorySecurityCollection()
    db, _ = _fake_db(col)
    await append_security_event(db, _sample_event(occurred_at=occurred))

    col.insert_one = AsyncMock(
        side_effect=DuplicateKeyError(
            "E11000 dup event_id",
            details={"keyPattern": {"event_id": 1}},
        )
    )
    with pytest.raises(SecurityAuditError, match="Duplicate key error"):
        await append_security_event(db, _sample_event(occurred_at=occurred))

    col.insert_one = AsyncMock(
        side_effect=DuplicateKeyError(
            "E11000 other",
            details={"keyPattern": {"other_field": 1}},
        )
    )
    with pytest.raises(SecurityAuditError, match="Duplicate key error"):
        await append_security_event(db, _sample_event(occurred_at=occurred))

    col.insert_one = AsyncMock(side_effect=DuplicateKeyError("E11000 unknown"))
    with pytest.raises(SecurityAuditError, match="Duplicate key error"):
        await append_security_event(db, _sample_event(occurred_at=occurred))


@pytest.mark.asyncio
async def test_append_wraps_pymongo_failure_as_security_audit_error(monkeypatch):
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    col = _InMemorySecurityCollection()
    col.insert_one = AsyncMock(side_effect=PyMongoError("write concern failed"))
    db, _ = _fake_db(col)

    with pytest.raises(SecurityAuditError):
        await append_security_event(db, _sample_event())


@pytest.mark.asyncio
async def test_correlation_middleware_and_ml_client_ignore_untrusted_headers():
    app = FastAPI()
    app.add_middleware(CorrelationIdMiddleware)

    @app.get("/probe")
    async def _probe(request: Request):
        return {
            "correlation_id": request.state.correlation_id,
            "security_correlation_id": request.state.security_correlation_id,
            "ctx_security_correlation_id": get_security_correlation_id(),
        }

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            "/probe",
            headers={"X-Correlation-ID": "attacker-controlled-id"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["correlation_id"] == "attacker-controlled-id"
    assert body["security_correlation_id"] != "attacker-controlled-id"
    assert uuid.UUID(body["security_correlation_id"]).version == 4
    assert body["ctx_security_correlation_id"] == body["security_correlation_id"]

    ml = MLClient()
    ml.api_key = "test-ml-api-key"
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"ok": True}
    ml.client.request = AsyncMock(return_value=mock_resp)

    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(correlation_id="attacker-controlled-id")
    try:
        await ml._make_request("POST", "/detect-faces", {"a": 1})
        _, kwargs = ml.client.request.call_args
        assert kwargs["headers"] is None

        structlog.contextvars.bind_contextvars(
            security_correlation_id="srv-sec-corr-99"
        )
        await ml._make_request("POST", "/detect-faces", {"a": 1})
        _, kwargs = ml.client.request.call_args
        assert kwargs["headers"] == {"X-Correlation-ID": "srv-sec-corr-99"}
    finally:
        structlog.contextvars.clear_contextvars()
        await ml.close()
