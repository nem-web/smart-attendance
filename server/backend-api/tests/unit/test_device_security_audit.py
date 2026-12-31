"""Unit tests for Stage 2.3.1 WebAuthn & attendance-device security-event bridge."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bson import ObjectId
import mongomock
import pytest
from pymongo.errors import DuplicateKeyError, PyMongoError
import structlog
from structlog.testing import capture_logs

from app.db.indexes import reset_security_event_indexes_ready
from app.schemas.attendance_security_event import (
    SecurityEventCategory,
    SecurityEventOutcome,
    SecurityEventType,
    SecurityReasonCode,
)
from app.services.attendance_device_service import (
    AUDIT,
    REGISTRY,
    RECONCILE_BACKOFF_MAX_SECONDS,
    AttendanceDeviceConflict,
    _compute_reconcile_backoff,
    credential_id_hash,
    emit_device_auth_rejection_event,
    enroll_or_replace,
    get_status,
    hmac_digest,
    reconcile_pending_device_security_events,
    replay_quarantined_device_security_event,
    revoke_active,
)
from app.services.security_audit import (
    SECURITY_EVENTS_COLLECTION,
    compute_idempotency_fingerprint,
)

_TEST_IDEMPOTENCY_KEY = "device-test-stable-idem-hmac-key-32bytes!"
_TEST_HMAC_KEY = "device-test-pseudonym-hmac-key-32bytes!!"


@pytest.fixture(autouse=True)
def _hmac_env_and_readiness(monkeypatch):
    reset_security_event_indexes_ready()
    monkeypatch.setenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", _TEST_IDEMPOTENCY_KEY)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY", _TEST_HMAC_KEY)
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY_VERSION", "v1")
    monkeypatch.delenv("SECURITY_AUDIT_HMAC_PREVIOUS_KEYS", raising=False)
    yield
    reset_security_event_indexes_ready()


class _Cursor:
    def __init__(self, docs):
        self._docs = iter(docs)

    def sort(self, key, direction=None):
        docs = list(self._docs)
        keys = [(key, direction)] if isinstance(key, str) else key
        for field, order in reversed(keys):
            docs.sort(
                key=lambda d: (
                    (d.get(field) is None, d.get(field) or 0)
                    if isinstance(d.get(field), (int, float)) or d.get(field) is None
                    else (False, d.get(field))
                ),
                reverse=order < 0,
            )
        self._docs = iter(docs)
        return self

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self._docs)
        except StopIteration:
            raise StopAsyncIteration


class _Collection:
    def __init__(self, collection):
        self._collection = collection

    async def index_information(self):
        return self._collection.index_information()

    async def find_one(self, filter=None):
        return self._collection.find_one(filter or {})

    async def insert_one(self, doc):
        await asyncio.sleep(0)
        try:
            return self._collection.insert_one(doc)
        except DuplicateKeyError as exc:
            if (
                self._collection.name == SECURITY_EVENTS_COLLECTION
                and "idempotency_fingerprint" in doc
                and self._collection.find_one(
                    {
                        "source": doc.get("source"),
                        "idempotency_fingerprint": doc.get("idempotency_fingerprint"),
                    }
                )
                is not None
            ):
                raise DuplicateKeyError(
                    str(exc),
                    details={
                        "keyPattern": {
                            "source": 1,
                            "idempotency_fingerprint": 1,
                        }
                    },
                ) from exc
            raise

    async def update_one(self, filter, update):
        return self._collection.update_one(filter, update)

    async def delete_one(self, filter):
        return self._collection.delete_one(filter)

    async def find_one_and_update(self, filter, update, return_document=None):
        return self._collection.find_one_and_update(
            filter, update, return_document=return_document
        )

    def find(self, filter=None):
        return _Cursor(list(self._collection.find(filter or {})))


class _Db:
    def __init__(self):
        self._db = mongomock.MongoClient().db
        registry = self._db[REGISTRY]
        registry.create_index("credential_id_hash", unique=True)
        registry.create_index(
            "user_id",
            unique=True,
            partialFilterExpression={"status": "active"},
            name="one_active_attendance_device_per_user",
        )
        registry.create_index(
            "user_id",
            unique=True,
            partialFilterExpression={"status": "pending"},
            name="one_pending_attendance_device_per_user",
        )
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


def _user(db, **extra):
    doc = {"_id": ObjectId(), "role": "student", "is_verified": True, **extra}
    db._db.users.insert_one(doc)
    return doc


def _verification(credential_id=b"raw-credential-secret-bytes"):
    return SimpleNamespace(
        credential_id=credential_id,
        credential_public_key=b"raw-public-key-secret",
        sign_count=0,
    )


@pytest.mark.asyncio
async def test_enrollment_emits_device_registered_with_genuine_hmac_and_no_leak():
    db = _Db()
    user = _user(db)

    with capture_logs() as logs:
        status = await enroll_or_replace(db, user, _verification())

    assert status["has_active_device"] is True
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["event_type"] == SecurityEventType.DEVICE_REGISTERED.value
    assert ev["category"] == SecurityEventCategory.LIFECYCLE.value
    assert ev["outcome_status"] == SecurityEventOutcome.SUCCEEDED.value
    assert ev["reason_code"] == SecurityReasonCode.DEVICE_ENROLLED.value
    assert ev["actor_id"] == str(user["_id"])
    assert ev["student_id"] == str(user["_id"])

    raw_sha256 = credential_id_hash(b"raw-credential-secret-bytes")
    expected_hmac = hmac_digest(raw_sha256, purpose="device_credential")
    assert ev["metadata"]["credential_id_hmac"] == expected_hmac
    assert ev["metadata"]["credential_id_hmac"] != raw_sha256
    assert ev["metadata"]["verification_method"] == "webauthn"

    # No raw credential, public key, or HMAC secrets in DB or logs.
    assert "raw-credential-secret-bytes" not in str(ev)
    assert "raw-public-key-secret" not in str(ev)
    assert _TEST_HMAC_KEY not in str(ev)
    assert _TEST_IDEMPOTENCY_KEY not in str(ev)
    assert "raw-credential-secret-bytes" not in str(logs)
    assert _TEST_HMAC_KEY not in str(logs)
    assert _TEST_IDEMPOTENCY_KEY not in str(logs)


@pytest.mark.asyncio
async def test_replacement_emits_revoked_and_replaced_with_previous_hmac():
    db = _Db()
    user = _user(db)
    await enroll_or_replace(db, user, _verification(b"old-cred"))
    await enroll_or_replace(
        db, user, _verification(b"new-cred"), recovery_verified=True
    )

    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    types = [e["event_type"] for e in events]
    assert types == [
        SecurityEventType.DEVICE_REGISTERED.value,
        SecurityEventType.DEVICE_REVOKED.value,
        SecurityEventType.DEVICE_REPLACED.value,
    ]
    replaced = events[2]
    old_hmac = hmac_digest(credential_id_hash(b"old-cred"), purpose="device_credential")
    new_hmac = hmac_digest(credential_id_hash(b"new-cred"), purpose="device_credential")
    assert replaced["metadata"]["credential_id_hmac"] == new_hmac
    assert replaced["metadata"]["previous_credential_id_hmac"] == old_hmac


@pytest.mark.asyncio
async def test_revocation_emits_device_revoked_and_preserves_legacy_audit():
    db = _Db()
    user = _user(db)
    await enroll_or_replace(db, user, _verification(b"cred-revoke"))
    status = await revoke_active(db, user, recovery_verified=True)

    assert status["has_active_device"] is False
    assert any(item["event"] == "revoked" for item in status["history"])
    events = list(
        db._db[SECURITY_EVENTS_COLLECTION].find(
            {"event_type": SecurityEventType.DEVICE_REVOKED.value}
        )
    )
    assert len(events) == 1
    assert events[0]["reason_code"] == SecurityReasonCode.DEVICE_REVOKED.value


@pytest.mark.asyncio
async def test_unauthorized_and_unregistered_device_attempts_emit_events():
    db = _Db()
    owner = _user(db)
    attacker = _user(db)
    await enroll_or_replace(db, owner, _verification(b"owner-cred"))

    # 1. Cross-account enrollment attempt raises conflict and emits unauthorized event.
    with pytest.raises(AttendanceDeviceConflict):
        await enroll_or_replace(
            db, attacker, _verification(b"owner-cred"), recovery_verified=True
        )

    unauth_events = list(
        db._db[SECURITY_EVENTS_COLLECTION].find(
            {"event_type": SecurityEventType.DEVICE_UNAUTHORIZED_ATTEMPT.value}
        )
    )
    assert len(unauth_events) == 1
    assert unauth_events[0]["reason_code"] == SecurityReasonCode.DEVICE_MISMATCH.value
    assert unauth_events[0]["actor_id"] == str(attacker["_id"])

    # 2. Unregistered student auth attempt emits device.unregistered_attempt.
    await emit_device_auth_rejection_event(db, attacker["_id"], None)
    unreg_events = list(
        db._db[SECURITY_EVENTS_COLLECTION].find(
            {"event_type": SecurityEventType.DEVICE_UNREGISTERED_ATTEMPT.value}
        )
    )
    assert len(unreg_events) == 1
    assert (
        unreg_events[0]["reason_code"] == SecurityReasonCode.DEVICE_UNREGISTERED.value
    )


@pytest.mark.asyncio
async def test_revocation_succeeds_when_security_event_insert_fails_and_reconciles_idempotently():
    db = _Db()
    user = _user(db)
    await enroll_or_replace(db, user, _verification(b"compromised-cred"))

    # Simulate security-audit DB outage during revocation.
    with (
        patch(
            "app.services.attendance_device_service.append_security_event",
            new=AsyncMock(side_effect=PyMongoError("audit db down")),
        ),
        capture_logs() as logs,
    ):
        status = await revoke_active(db, user, recovery_verified=True)

    assert status["has_active_device"] is False
    cred_doc = db._db[REGISTRY].find_one(
        {"credential_id_hash": credential_id_hash(b"compromised-cred")}
    )
    assert cred_doc["status"] == "revoked"
    legacy_revoked = db._db[AUDIT].find_one({"event": "revoked"})
    assert legacy_revoked["security_event_synced"] is False
    assert legacy_revoked["security_event_sync_failed"] is True
    assert any(
        entry.get("event") == "device_security_audit_bridge_failed" for entry in logs
    )

    # Reconcile pending legacy audit records -> persists missing security event.
    rec_1 = await reconcile_pending_device_security_events(db)
    assert rec_1 == {"processed": 1, "synced": 1, "failed": 0}

    revoked_sec = list(
        db._db[SECURITY_EVENTS_COLLECTION].find(
            {"event_type": SecurityEventType.DEVICE_REVOKED.value}
        )
    )
    assert len(revoked_sec) == 1
    first_event_id = revoked_sec[0]["event_id"]

    # Repeated reconciliation / replay of the same legacy audit record does not duplicate.
    db._db[AUDIT].update_one(
        {"_id": legacy_revoked["_id"]}, {"$set": {"security_event_synced": False}}
    )
    rec_2 = await reconcile_pending_device_security_events(db)
    assert rec_2 == {"processed": 1, "synced": 1, "failed": 0}
    revoked_sec_after = list(
        db._db[SECURITY_EVENTS_COLLECTION].find(
            {"event_type": SecurityEventType.DEVICE_REVOKED.value}
        )
    )
    assert len(revoked_sec_after) == 1
    assert revoked_sec_after[0]["event_id"] == first_event_id

    # Legacy get_status compatibility remains intact.
    refreshed_status = await get_status(db, user["_id"])
    assert refreshed_status["has_active_device"] is False
    assert any(h["event"] == "revoked" for h in refreshed_status["history"])


@pytest.mark.asyncio
async def test_sync_marker_update_failure_does_not_duplicate_on_reconciliation_retry():
    db = _Db()
    user = _user(db)

    orig_getitem = _Db.__getitem__

    class _FailingAuditUpdateCol(_Collection):
        async def update_one(self, filter, update):
            raise PyMongoError("legacy sync marker update failed")

    def _patched_getitem(self, name):
        col = orig_getitem(self, name)
        if name == AUDIT:
            return _FailingAuditUpdateCol(col._collection)
        return col

    with patch.object(_Db, "__getitem__", new=_patched_getitem):
        status = await enroll_or_replace(db, user, _verification(b"sync-fail-cred"))

    assert status["has_active_device"] is True
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    first_event_id = events[0]["event_id"]

    legacy = db._db[AUDIT].find_one({"event": "enrolled"})
    assert legacy.get("security_event_synced") is not True

    # Retry reconciliation: must NOT duplicate, and must mark legacy record synced.
    rec = await reconcile_pending_device_security_events(db)
    assert rec == {"processed": 1, "synced": 1, "failed": 0}

    events_after = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events_after) == 1
    assert events_after[0]["event_id"] == first_event_id

    legacy_after = db._db[AUDIT].find_one({"_id": legacy["_id"]})
    assert legacy_after["security_event_synced"] is True
    assert legacy_after["security_event_id"] == first_event_id


@pytest.mark.asyncio
async def test_replacement_event_reconciliation_recovers_both_revoked_and_replaced_idempotently():
    db = _Db()
    user = _user(db)
    await enroll_or_replace(db, user, _verification(b"old-replace-cred"))

    # Simulate security-audit store outage during replacement.
    with patch(
        "app.services.attendance_device_service.append_security_event",
        new=AsyncMock(side_effect=PyMongoError("audit store unavailable")),
    ):
        status = await enroll_or_replace(
            db, user, _verification(b"new-replace-cred"), recovery_verified=True
        )

    assert status["has_active_device"] is True
    assert (
        db._db[SECURITY_EVENTS_COLLECTION].count_documents({}) == 1
    )  # only initial enroll

    # Reconcile pending legacy audit records -> recovers both revoked and replaced.
    rec_1 = await reconcile_pending_device_security_events(db)
    assert rec_1 == {"processed": 2, "synced": 2, "failed": 0}

    all_events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(all_events) == 3
    by_type = {e["event_type"]: e for e in all_events}
    assert SecurityEventType.DEVICE_REVOKED.value in by_type
    assert SecurityEventType.DEVICE_REPLACED.value in by_type

    old_hmac = hmac_digest(
        credential_id_hash(b"old-replace-cred"), purpose="device_credential"
    )
    new_hmac = hmac_digest(
        credential_id_hash(b"new-replace-cred"), purpose="device_credential"
    )
    replaced = by_type[SecurityEventType.DEVICE_REPLACED.value]
    assert replaced["metadata"]["credential_id_hmac"] == new_hmac
    assert replaced["metadata"]["previous_credential_id_hmac"] == old_hmac

    # Re-running reconciliation on forced unsynced markers must remain idempotent.
    db._db[AUDIT].update_many(
        {"event": {"$in": ["revoked", "replaced"]}},
        {"$set": {"security_event_synced": False}},
    )
    rec_limited = await reconcile_pending_device_security_events(db, limit=1)
    assert rec_limited == {"processed": 1, "synced": 1, "failed": 0}
    rec_2 = await reconcile_pending_device_security_events(db, limit=10)
    assert rec_2 == {"processed": 1, "synced": 1, "failed": 0}
    assert db._db[SECURITY_EVENTS_COLLECTION].count_documents({}) == 3


@pytest.mark.asyncio
async def test_reconciliation_preserves_correlation_id_and_survives_hmac_key_rotation(
    monkeypatch,
):
    db = _Db()
    user = _user(db)

    orig_getitem = _Db.__getitem__

    class _FailingAuditUpdateCol(_Collection):
        async def update_one(self, filter, update):
            raise PyMongoError("sync marker failed")

    def _patched_getitem(self, name):
        col = orig_getitem(self, name)
        if name == AUDIT:
            return _FailingAuditUpdateCol(col._collection)
        return col

    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(security_correlation_id="req-corr-642")
    try:
        with patch.object(_Db, "__getitem__", new=_patched_getitem):
            await enroll_or_replace(db, user, _verification(b"rot-cred"))
    finally:
        structlog.contextvars.clear_contextvars()

    # Rotate pseudonymization key BEFORE reconciliation runs.
    monkeypatch.setenv(
        "SECURITY_AUDIT_HMAC_KEY", "rotated-device-hmac-key-32bytes-new!!"
    )
    monkeypatch.setenv("SECURITY_AUDIT_HMAC_KEY_VERSION", "v2")

    rec = await reconcile_pending_device_security_events(db)
    assert rec == {"processed": 1, "synced": 1, "failed": 0}
    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    assert events[0]["correlation_id"] == "req-corr-642"


@pytest.mark.asyncio
async def test_failed_reconcile_row_backs_off_without_blocking_newer_rows():
    db = _Db()
    now = datetime.now(timezone.utc)
    bad_id = ObjectId()
    good_id = ObjectId()
    user_id = ObjectId()
    cred_hash = credential_id_hash(b"good-cred")

    db._db[AUDIT].insert_one(
        {
            "_id": bad_id,
            "event": "enrolled",
            "user_id": user_id,
            "credential_id_hash": "not-a-valid-hash",
            "created_at": now,
            "security_event_retry_count": 0,
        }
    )
    db._db[AUDIT].insert_one(
        {
            "_id": good_id,
            "event": "revoked",
            "user_id": user_id,
            "credential_id_hash": cred_hash,
            "created_at": now,
            "security_event_retry_count": 0,
        }
    )

    with patch(
        "app.services.attendance_device_service.append_security_event",
        side_effect=[PyMongoError("bad row")],
    ):
        r1 = await reconcile_pending_device_security_events(db, limit=1)
        assert r1 == {"processed": 1, "synced": 0, "failed": 1}

    bad_doc = db._db[AUDIT].find_one({"_id": bad_id})
    assert bad_doc["security_event_retry_count"] == 1
    next_retry = bad_doc["security_event_next_retry_at"]
    if next_retry.tzinfo is None:
        next_retry = next_retry.replace(tzinfo=timezone.utc)
    assert next_retry > now

    # Next run with limit=1 skips the backed-off bad row and syncs the good row!
    r2 = await reconcile_pending_device_security_events(db, limit=1)
    assert r2 == {"processed": 1, "synced": 1, "failed": 0}
    good_doc = db._db[AUDIT].find_one({"_id": good_id})
    assert good_doc["security_event_synced"] is True


@pytest.mark.asyncio
async def test_transient_and_unknown_failures_remain_retryable_past_10_attempts_and_recover():
    db = _Db()
    user = _user(db)
    now = datetime.now(timezone.utc)
    audit_id = ObjectId()
    cred_hash = credential_id_hash(b"transient-cred")

    db._db[AUDIT].insert_one(
        {
            "_id": audit_id,
            "event": "enrolled",
            "user_id": user["_id"],
            "credential_id_hash": cred_hash,
            "created_at": now,
            "security_event_retry_count": 9,
        }
    )

    # Attempt 10: PyMongoError -> still retryable, never permanently failed.
    with patch(
        "app.services.attendance_device_service.append_security_event",
        new=AsyncMock(side_effect=PyMongoError("temporary mongodb outage")),
    ):
        r10 = await reconcile_pending_device_security_events(db)
        assert r10 == {"processed": 1, "synced": 0, "failed": 1}

    doc_10 = db._db[AUDIT].find_one({"_id": audit_id})
    assert doc_10["security_event_retry_count"] == 10
    assert doc_10.get("security_event_permanently_failed") is not True
    assert doc_10.get("security_event_quarantined") is not True

    # Make due and hit attempt 11 with an unknown/unexpected RuntimeError.
    db._db[AUDIT].update_one(
        {"_id": audit_id},
        {"$set": {"security_event_next_retry_at": now - timedelta(seconds=1)}},
    )
    with patch(
        "app.services.attendance_device_service.append_security_event",
        new=AsyncMock(side_effect=RuntimeError("unexpected runtime error")),
    ):
        r11 = await reconcile_pending_device_security_events(db)
        assert r11 == {"processed": 1, "synced": 0, "failed": 1}

    doc_11 = db._db[AUDIT].find_one({"_id": audit_id})
    assert doc_11["security_event_retry_count"] == 11
    assert doc_11.get("security_event_permanently_failed") is not True
    assert doc_11.get("security_event_quarantined") is not True

    # Once MongoDB recovers and next_retry_at is due, attempt 12 succeeds!
    db._db[AUDIT].update_one(
        {"_id": audit_id},
        {"$set": {"security_event_next_retry_at": now - timedelta(seconds=1)}},
    )
    r12 = await reconcile_pending_device_security_events(db)
    assert r12 == {"processed": 1, "synced": 1, "failed": 0}
    doc_12 = db._db[AUDIT].find_one({"_id": audit_id})
    assert doc_12["security_event_synced"] is True
    assert "security_event_retry_count" not in doc_12
    assert "security_event_next_retry_at" not in doc_12
    assert db._db[SECURITY_EVENTS_COLLECTION].count_documents({}) == 1


def test_reconcile_backoff_grows_with_jitter_and_respects_max_cap():
    d1 = _compute_reconcile_backoff(1)
    d4 = _compute_reconcile_backoff(4)
    d50 = _compute_reconcile_backoff(50)

    assert d1.total_seconds() >= 240.0  # 5m * 0.8
    assert d1.total_seconds() <= 300.0  # 5m
    assert d4 > d1
    assert d4.total_seconds() <= RECONCILE_BACKOFF_MAX_SECONDS
    assert d50.total_seconds() <= RECONCILE_BACKOFF_MAX_SECONDS
    assert d50.total_seconds() >= RECONCILE_BACKOFF_MAX_SECONDS * 0.8


@pytest.mark.asyncio
async def test_malformed_record_is_quarantined_and_excluded_from_auto_retries():
    db = _Db()
    now = datetime.now(timezone.utc)
    bad_id = ObjectId()

    db._db[AUDIT].insert_one(
        {
            "_id": bad_id,
            "event": "enrolled",
            "user_id": ObjectId(),
            "credential_id_hash": "",  # Missing mandatory credential_id_hash
            "created_at": now,
            "security_event_retry_count": 0,
        }
    )

    r1 = await reconcile_pending_device_security_events(db)
    assert r1 == {"processed": 1, "synced": 0, "failed": 1}

    bad_doc = db._db[AUDIT].find_one({"_id": bad_id})
    assert bad_doc is not None
    assert bad_doc["security_event_quarantined"] is True
    assert bad_doc["security_event_permanently_failed"] is True
    assert bad_doc["security_event_quarantine_reason"] == "missing_mandatory_fields"
    assert (
        bad_doc["security_event_quarantine_classification"]
        == "permanent_invalid_record"
    )
    assert bad_doc.get("security_event_quarantined_at") is not None

    # Subsequent automatic scheduler runs skip the quarantined record.
    r2 = await reconcile_pending_device_security_events(db)
    assert r2 == {"processed": 0, "synced": 0, "failed": 0}


@pytest.mark.asyncio
async def test_manual_replay_restores_quarantined_record_idempotently_and_preserves_metadata():
    db = _Db()
    user = _user(db)
    occurred_at = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc)
    audit_id = ObjectId()
    cred_hash = credential_id_hash(b"replay-cred")
    prev_hash = credential_id_hash(b"replay-prev-cred")
    saved_hmac = hmac_digest(cred_hash, purpose="device_credential")
    saved_prev_hmac = hmac_digest(prev_hash, purpose="device_credential")

    db._db[AUDIT].insert_one(
        {
            "_id": audit_id,
            "event": "replaced",
            "user_id": user["_id"],
            "credential_id_hash": cred_hash,
            "previous_credential_id_hash": prev_hash,
            "created_at": occurred_at,
            "security_correlation_id": "corr-quarantine-replay-1",
            "security_event_credential_hmac": saved_hmac,
            "security_event_prev_credential_hmac": saved_prev_hmac,
            "security_event_synced": False,
            "security_event_permanently_failed": True,
            "security_event_quarantined": True,
            "security_event_quarantine_reason": "manual_hold",
            "security_event_quarantine_classification": "permanent_invalid_record",
            "security_event_quarantined_at": occurred_at,
        }
    )

    # Failed replay leaves quarantine state intact.
    with patch(
        "app.services.attendance_device_service.append_security_event",
        new=AsyncMock(side_effect=PyMongoError("db still down")),
    ):
        with pytest.raises(PyMongoError):
            await replay_quarantined_device_security_event(db, str(audit_id))

    still_q = db._db[AUDIT].find_one({"_id": audit_id})
    assert still_q["security_event_quarantined"] is True
    assert still_q["security_event_permanently_failed"] is True
    assert still_q["security_event_quarantine_reason"] == "manual_hold"

    # Successful replay clears quarantine and preserves HMAC/correlation/idempotency.
    res1 = await replay_quarantined_device_security_event(db, str(audit_id))
    assert res1["already_synced"] is False
    assert res1["replayed"] is False

    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    ev = events[0]
    assert ev["correlation_id"] == "corr-quarantine-replay-1"
    assert ev["metadata"]["credential_id_hmac"] == saved_hmac
    assert ev["metadata"]["previous_credential_id_hmac"] == saved_prev_hmac

    cleared = db._db[AUDIT].find_one({"_id": audit_id})
    assert cleared["security_event_synced"] is True
    assert cleared["security_event_id"] == ev["event_id"]
    assert "security_event_quarantined" not in cleared
    assert "security_event_permanently_failed" not in cleared
    assert "security_event_quarantine_reason" not in cleared

    # Repeating replay is idempotent and does not duplicate.
    res2 = await replay_quarantined_device_security_event(db, str(audit_id))
    assert res2["already_synced"] is True
    assert res2["event_id"] == ev["event_id"]
    assert db._db[SECURITY_EVENTS_COLLECTION].count_documents({}) == 1


@pytest.mark.asyncio
async def test_legacy_permanently_failed_without_quarantine_is_retried_and_recovers():
    db = _Db()
    user = _user(db)
    occurred_at = datetime(2026, 12, 30, 8, 30, 0, tzinfo=timezone.utc)
    legacy_id = ObjectId()
    quarantined_id = ObjectId()
    cred_hash = credential_id_hash(b"legacy-perm-failed-cred")
    saved_hmac = hmac_digest(cred_hash, purpose="device_credential")

    # Legacy record from old 10-attempt cutoff: no security_event_quarantined marker.
    db._db[AUDIT].insert_one(
        {
            "_id": legacy_id,
            "event": "enrolled",
            "user_id": user["_id"],
            "credential_id_hash": cred_hash,
            "created_at": occurred_at,
            "security_correlation_id": "corr-legacy-perm-1",
            "security_event_credential_hmac": saved_hmac,
            "security_event_synced": False,
            "security_event_sync_failed": True,
            "security_event_permanently_failed": True,
            "security_event_retry_count": 10,
            "security_event_next_retry_at": occurred_at,
        }
    )
    # Explicitly quarantined record must remain excluded from automatic retry.
    db._db[AUDIT].insert_one(
        {
            "_id": quarantined_id,
            "event": "enrolled",
            "user_id": user["_id"],
            "credential_id_hash": "",
            "created_at": occurred_at,
            "security_event_synced": False,
            "security_event_permanently_failed": True,
            "security_event_quarantined": True,
            "security_event_quarantine_reason": "missing_mandatory_fields",
        }
    )

    # First retry encounters another transient DB error: legacy record is retried,
    # quarantined record is skipped.
    with patch(
        "app.services.attendance_device_service.append_security_event",
        new=AsyncMock(side_effect=PyMongoError("transient db error")),
    ):
        r1 = await reconcile_pending_device_security_events(db)
        assert r1 == {"processed": 1, "synced": 0, "failed": 1}

    after_fail = db._db[AUDIT].find_one({"_id": legacy_id})
    assert after_fail["security_event_retry_count"] == 11
    assert "security_event_permanently_failed" not in after_fail

    # Once due and DB recovers, legacy record syncs and clears stale failure fields.
    db._db[AUDIT].update_one(
        {"_id": legacy_id},
        {"$set": {"security_event_next_retry_at": occurred_at}},
    )
    r2 = await reconcile_pending_device_security_events(db)
    assert r2 == {"processed": 1, "synced": 1, "failed": 0}

    synced_doc = db._db[AUDIT].find_one({"_id": legacy_id})
    assert synced_doc["security_event_synced"] is True
    assert "security_event_permanently_failed" not in synced_doc
    assert "security_event_sync_failed" not in synced_doc
    assert "security_event_retry_count" not in synced_doc
    assert "security_event_next_retry_at" not in synced_doc

    events = list(db._db[SECURITY_EVENTS_COLLECTION].find())
    assert len(events) == 1
    assert events[0]["correlation_id"] == "corr-legacy-perm-1"
    assert events[0]["metadata"]["credential_id_hmac"] == saved_hmac
    expected_fp, _ = compute_idempotency_fingerprint(
        source="attendance_device_service",
        raw_idempotency_key=f"device:enrolled:{legacy_id}",
    )
    assert events[0]["idempotency_fingerprint"] == expected_fp

    # Quarantined record remains untouched and excluded; re-running is a no-op.
    r3 = await reconcile_pending_device_security_events(db)
    assert r3 == {"processed": 0, "synced": 0, "failed": 0}
    q_doc = db._db[AUDIT].find_one({"_id": quarantined_id})
    assert q_doc["security_event_quarantined"] is True
