"""Exclusive attendance-device lifecycle tests (issue #638).

Uses mongomock (already a test dependency) behind a thin async adapter,
with the same unique/partial indexes production creates, so ownership
collision and concurrent-enrollment behaviour are exercised against
real index enforcement rather than mocked success paths.
"""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import mongomock
import pytest
from bson import ObjectId

from app.services.attendance_device_service import (
    AttendanceDeviceConflict,
    RecoveryVerificationRequired,
    credential_id_hash,
    enroll_or_replace,
    get_status,
    revoke_active,
)


class _Cursor:
    def __init__(self, docs):
        self._docs = iter(docs)

    def sort(self, key, direction=None):
        docs = list(self._docs)
        keys = [(key, direction)] if isinstance(key, str) else key
        for field, order in reversed(keys):
            docs.sort(key=lambda d: d.get(field), reverse=order < 0)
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

    async def find_one(self, filter=None):
        return self._collection.find_one(filter or {})

    async def insert_one(self, doc):
        await asyncio.sleep(0)
        return self._collection.insert_one(doc)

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
        registry = self._db.attendance_device_credentials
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

    def __getitem__(self, name):
        return _Collection(self._db[name])

    def __getattr__(self, name):
        return _Collection(self._db[name])


def _user(db, **extra):
    doc = {"_id": ObjectId(), "role": "student", "is_verified": True, **extra}
    db._db.users.insert_one(doc)
    return doc


def _verification(credential_id=b"credential-one"):
    return SimpleNamespace(
        credential_id=credential_id,
        credential_public_key=b"public-key-material",
        sign_count=0,
    )


@pytest.mark.asyncio
async def test_enroll_one_active_device_and_status_is_sanitized():
    db = _Db()
    user = _user(db)
    status = await enroll_or_replace(db, user, _verification())
    assert status["has_active_device"] is True
    assert (
        status["credential_fingerprint"] == credential_id_hash(b"credential-one")[:12]
    )
    assert "credential-one" not in str(status)
    assert "public-key" not in str(status)
    audit = list(db._db.attendance_device_audit.find())
    assert audit[0]["event"] == "enrolled"
    assert "credential_id" not in audit[0]


@pytest.mark.asyncio
async def test_second_device_requires_recovery_then_replacement_revokes_prior():
    db = _Db()
    user = _user(db)
    await enroll_or_replace(db, user, _verification(b"old"))
    with pytest.raises(RecoveryVerificationRequired):
        await enroll_or_replace(db, user, _verification(b"new"))
    status = await enroll_or_replace(
        db, user, _verification(b"new"), recovery_verified=True
    )
    assert status["has_active_device"] is True
    registry = list(db._db.attendance_device_credentials.find())
    by_hash = {doc["credential_id_hash"]: doc["status"] for doc in registry}
    assert by_hash[credential_id_hash(b"old")] == "revoked"
    assert by_hash[credential_id_hash(b"new")] == "active"
    embedded = db._db.users.find_one({"_id": user["_id"]})["webauthn_credentials"]
    assert {c["status"] for c in embedded} == {"revoked", "active"}
    events = [e["event"] for e in db._db.attendance_device_audit.find()]
    assert "revoked" in events and "replaced" in events


@pytest.mark.asyncio
async def test_credential_owned_by_another_student_cannot_be_registered():
    db = _Db()
    first, second = _user(db), _user(db)
    await enroll_or_replace(db, first, _verification())
    with pytest.raises(AttendanceDeviceConflict):
        await enroll_or_replace(db, second, _verification(), recovery_verified=True)
    assert (await get_status(db, second["_id"]))["has_active_device"] is False


@pytest.mark.asyncio
async def test_concurrent_enrollments_leave_exactly_one_active():
    db = _Db()
    user = _user(db)
    results = await asyncio.gather(
        enroll_or_replace(db, user, _verification(b"race-a")),
        enroll_or_replace(db, user, _verification(b"race-b")),
        return_exceptions=True,
    )
    successes = [r for r in results if not isinstance(r, Exception)]
    failures = [r for r in results if isinstance(r, Exception)]
    assert len(successes) == 1
    assert len(failures) == 1
    active = list(db._db.attendance_device_credentials.find({"status": "active"}))
    assert len(active) == 1


@pytest.mark.asyncio
async def test_revocation_requires_recovery_and_is_audited(monkeypatch):
    db = _Db()
    user = _user(db)
    monkeypatch.setattr(
        "app.services.attendance_device_service._now",
        lambda: datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    await enroll_or_replace(db, user, _verification())
    with pytest.raises(RecoveryVerificationRequired):
        await revoke_active(db, user)
    status = await revoke_active(db, user, recovery_verified=True)
    assert status["has_active_device"] is False
    assert status["history"][0]["event"] == "revoked"


@pytest.mark.asyncio
async def test_legacy_trusted_device_and_embedded_credential_migrate():
    db = _Db()
    import base64

    legacy_id = base64.urlsafe_b64encode(b"legacy-cred").decode().rstrip("=")
    user = _user(
        db,
        trusted_device_id="legacy-uuid",
        webauthn_credentials=[
            {"credential_id": legacy_id, "public_key": "cGs", "sign_count": 3}
        ],
    )
    status = await get_status(db, user["_id"], user)
    assert status["has_active_device"] is True
    assert status["has_legacy_trusted_device"] is True
    assert status["migration_required"] is False
    stored = db._db.users.find_one({"_id": user["_id"]})
    assert stored["trusted_device_id"] == "legacy-uuid"  # never deleted
    assert stored["webauthn_credentials"][0]["status"] == "active"


@pytest.mark.asyncio
async def test_legacy_only_user_reports_migration_required():
    db = _Db()
    user = _user(db, trusted_device_id="legacy-uuid")
    status = await get_status(db, user["_id"], user)
    assert status["has_active_device"] is False
    assert status["migration_required"] is True
