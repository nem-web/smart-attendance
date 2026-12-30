"""Exclusive attendance-device credential lifecycle (issue #638).

Registry collection ``attendance_device_credentials`` is the source of
truth for QR attendance ownership; status is mirrored into the legacy
embedded ``users.webauthn_credentials`` array, and authentication also
checks the registry, so a stale mirror cannot resurrect a revoked
credential.  Legacy embedded credentials are adopted (first active,
extras revoked, nothing deleted) and ``trusted_device_id`` is untouched.

Unique/partial indexes (app.db.indexes) enforce one owner per
credential and one active + one pending claim per student under
concurrency.  Replacement is staged ``pending`` (with expiry), the
previous credential is revoked, then the replacement is activated.
Audit records store only a SHA-256 hash of the credential id.

Synced passkeys may sync across devices and user verification proves
local unlock, not possession of one specific phone: this proves
exclusive credential ownership, not hardware binding.  See
docs/attendance-device-lifecycle.md.
"""

import base64
import hashlib
import logging
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

logger = logging.getLogger(__name__)

ACTIVE = "active"
PENDING = "pending"
REVOKED = "revoked"
REGISTRY = "attendance_device_credentials"
AUDIT = "attendance_device_audit"
PENDING_TTL = timedelta(minutes=15)


class AttendanceDeviceConflict(Exception):
    """Would violate one-active / one-owner exclusivity."""


class RecoveryVerificationRequired(Exception):
    """Replacement/revocation needs the email recovery OTP first."""


def _now():
    return datetime.now(timezone.utc)


def _b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(value):
    if isinstance(value, bytes):
        return value
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def credential_id_hash(credential_id):
    if isinstance(credential_id, str):
        credential_id = _unb64(credential_id)
    return hashlib.sha256(credential_id).hexdigest()


async def _audit(db, event, user_id, cred_hash, previous_hash=None, reason=None):
    await db[AUDIT].insert_one(
        {
            "event": event,
            "user_id": user_id,
            "credential_id_hash": cred_hash,
            "previous_credential_id_hash": previous_hash,
            "reason": reason,
            "created_at": _now(),
        }
    )


async def _mirror_status(db, user_id, credential_id_b64, status, cred_hash):
    result = await db.users.update_one(
        {"_id": user_id, "webauthn_credentials.credential_id": credential_id_b64},
        {
            "$set": {
                "webauthn_credentials.$.status": status,
                "webauthn_credentials.$.credential_id_hash": cred_hash,
            }
        },
    )
    return result.matched_count > 0


async def clear_stale_pending(db, user_id):
    """Drop an expired pending claim so a crashed enrollment cannot
    permanently block the student (partial unique pending index)."""
    pending = await db[REGISTRY].find_one({"user_id": user_id, "status": PENDING})
    if pending is None:
        return
    expires_at = pending.get("pending_expires_at") or pending.get("updated_at")
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at is None or _now() > expires_at:
        await db[REGISTRY].delete_one({"_id": pending["_id"], "status": PENDING})
        await _audit(
            db,
            "pending_expired",
            user_id,
            pending["credential_id_hash"],
            reason="stale_pending",
        )


async def adopt_legacy_credentials(db, user_doc, exclude_hash=None):
    """Register pre-lifecycle embedded credentials as active (first) or
    revoked (extras).  ``exclude_hash`` skips the credential currently
    being enrolled so a first enrollment is not adopted as legacy.  If a
    credential is already owned by another account, this student's
    embedded copy is marked revoked so it cannot authenticate."""
    user_id = user_doc["_id"]
    if await db[REGISTRY].find_one({"user_id": user_id}):
        return
    embedded = [
        cred
        for cred in (user_doc.get("webauthn_credentials") or [])
        if credential_id_hash(cred["credential_id"]) != exclude_hash
    ]
    for index, cred in enumerate(embedded):
        if cred.get("status") == REVOKED:
            continue
        cred_hash = credential_id_hash(cred["credential_id"])
        status = ACTIVE if index == 0 else REVOKED
        try:
            await db[REGISTRY].insert_one(
                {
                    "user_id": user_id,
                    "credential_id": cred["credential_id"],
                    "credential_id_hash": cred_hash,
                    "public_key": cred.get("public_key"),
                    "sign_count": cred.get("sign_count", 0),
                    "status": status,
                    "legacy_adopted": True,
                    "created_at": cred.get("created_at") or _now(),
                    "updated_at": _now(),
                }
            )
        except DuplicateKeyError:
            await _mirror_status(db, user_id, cred["credential_id"], REVOKED, cred_hash)
            await _audit(
                db, "legacy_conflict", user_id, cred_hash, reason="owned_elsewhere"
            )
            continue
        await _mirror_status(db, user_id, cred["credential_id"], status, cred_hash)
        await _audit(db, "legacy_adopted", user_id, cred_hash, reason=status)


async def get_active_credential(db, user_id):
    return await db[REGISTRY].find_one({"user_id": user_id, "status": ACTIVE})


async def is_registry_active(db, user_id, credential_id_b64):
    if not credential_id_b64:
        return False
    doc = await db[REGISTRY].find_one(
        {"credential_id_hash": credential_id_hash(credential_id_b64)}
    )
    return bool(doc and doc.get("user_id") == user_id and doc.get("status") == ACTIVE)


async def enroll_or_replace(db, user_doc, verification, recovery_verified=False):
    user_id = user_doc["_id"]
    credential_id_b64 = _b64(verification.credential_id)
    cred_hash = credential_id_hash(verification.credential_id)
    await clear_stale_pending(db, user_id)
    await adopt_legacy_credentials(db, user_doc, exclude_hash=cred_hash)

    existing = await db[REGISTRY].find_one({"credential_id_hash": cred_hash})
    if existing is not None and existing.get("user_id") != user_id:
        raise AttendanceDeviceConflict(
            "This credential is already registered to another account."
        )
    active = await get_active_credential(db, user_id)
    active_hash = active["credential_id_hash"] if active else None
    if active is not None and active_hash == cred_hash:
        return await get_status(db, user_id)
    if active is not None and not recovery_verified:
        raise RecoveryVerificationRequired(
            "An active attendance device already exists. Complete the "
            "recovery verification to replace it."
        )

    staged = {
        "user_id": user_id,
        "credential_id": credential_id_b64,
        "credential_id_hash": cred_hash,
        "public_key": _b64(verification.credential_public_key),
        "sign_count": verification.sign_count,
        "status": PENDING,
        "pending_expires_at": _now() + PENDING_TTL,
        "updated_at": _now(),
    }
    try:
        if existing is not None:
            claimed = await db[REGISTRY].find_one_and_update(
                {"_id": existing["_id"], "status": REVOKED},
                {"$set": staged, "$unset": {"revoked_at": "", "revoke_reason": ""}},
                return_document=ReturnDocument.AFTER,
            )
            if claimed is None:
                raise AttendanceDeviceConflict(
                    "Credential state changed concurrently; retry enrollment."
                )
            staged_id = claimed["_id"]
        else:
            staged["created_at"] = _now()
            staged_id = (await db[REGISTRY].insert_one(staged)).inserted_id
    except DuplicateKeyError as exc:
        raise AttendanceDeviceConflict(
            "This credential is already registered, or another enrollment "
            "is already in progress."
        ) from exc

    try:
        if active is not None:
            revoked = await db[REGISTRY].find_one_and_update(
                {"_id": active["_id"], "status": ACTIVE},
                {
                    "$set": {
                        "status": REVOKED,
                        "revoked_at": _now(),
                        "revoke_reason": "replaced",
                        "updated_at": _now(),
                    }
                },
                return_document=ReturnDocument.AFTER,
            )
            if revoked is None:
                raise AttendanceDeviceConflict(
                    "Active credential changed concurrently; retry enrollment."
                )
            await _mirror_status(
                db, user_id, active["credential_id"], REVOKED, active_hash
            )
            await _audit(db, "revoked", user_id, active_hash, reason="replaced")
        activated = await db[REGISTRY].find_one_and_update(
            {"_id": staged_id, "status": PENDING},
            {
                "$set": {
                    "status": ACTIVE,
                    "activated_at": _now(),
                    "updated_at": _now(),
                },
                "$unset": {"pending_expires_at": ""},
            },
            return_document=ReturnDocument.AFTER,
        )
        if activated is None:
            raise AttendanceDeviceConflict(
                "Credential state changed concurrently; retry enrollment."
            )
    except Exception:
        await db[REGISTRY].delete_one({"_id": staged_id, "status": PENDING})
        raise

    if await is_registry_active(db, user_id, credential_id_b64):
        if not await _mirror_status(db, user_id, credential_id_b64, ACTIVE, cred_hash):
            await db.users.update_one(
                {"_id": user_id},
                {
                    "$push": {
                        "webauthn_credentials": {
                            "credential_id": credential_id_b64,
                            "public_key": staged["public_key"],
                            "sign_count": verification.sign_count,
                            "status": ACTIVE,
                            "credential_id_hash": cred_hash,
                            "created_at": _now(),
                        }
                    }
                },
            )
    await _audit(
        db,
        "replaced" if active is not None else "enrolled",
        user_id,
        cred_hash,
        previous_hash=active_hash,
    )
    await db.users.update_one(
        {"_id": user_id},
        {
            "$set": {
                "attendance_credential_hash": cred_hash,
                "attendance_device_migrated_at": _now(),
            }
        },
    )
    return await get_status(db, user_id)


async def revoke_active(db, user_doc, recovery_verified=False, reason="user_revoked"):
    user_id = user_doc["_id"]
    await adopt_legacy_credentials(db, user_doc)
    active = await get_active_credential(db, user_id)
    if active is None:
        return await get_status(db, user_id)
    if not recovery_verified:
        raise RecoveryVerificationRequired(
            "Complete the recovery verification to revoke this device."
        )
    revoked = await db[REGISTRY].find_one_and_update(
        {"_id": active["_id"], "status": ACTIVE},
        {
            "$set": {
                "status": REVOKED,
                "revoked_at": _now(),
                "revoke_reason": reason,
                "updated_at": _now(),
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    if revoked is None:
        raise AttendanceDeviceConflict(
            "Active credential changed concurrently; retry revocation."
        )
    await _mirror_status(
        db, user_id, active["credential_id"], REVOKED, active["credential_id_hash"]
    )
    await _audit(db, "revoked", user_id, active["credential_id_hash"], reason=reason)
    await db.users.update_one(
        {"_id": user_id}, {"$unset": {"attendance_credential_hash": ""}}
    )
    return await get_status(db, user_id)


async def get_status(db, user_id, user_doc=None):
    if isinstance(user_id, str) and ObjectId.is_valid(user_id):
        user_id = ObjectId(user_id)
    if user_doc is None:
        user_doc = await db.users.find_one({"_id": user_id}) or {}
    if user_doc.get("_id"):
        await clear_stale_pending(db, user_id)
        await adopt_legacy_credentials(db, user_doc)
    active = await get_active_credential(db, user_id)
    history = []
    cursor = (
        db[AUDIT].find({"user_id": user_id}).sort([("created_at", -1), ("_id", -1)])
    )
    async for event in cursor:
        history.append(
            {
                "event": event.get("event"),
                "credential_fingerprint": (event.get("credential_id_hash") or "")[:12],
                "reason": event.get("reason"),
                "created_at": event.get("created_at"),
            }
        )
        if len(history) >= 20:
            break
    has_legacy = bool(user_doc.get("trusted_device_id"))
    return {
        "has_active_device": active is not None,
        "status": ACTIVE if active is not None else "none",
        "credential_fingerprint": active["credential_id_hash"][:12] if active else None,
        "enrolled_at": (active.get("activated_at") or active.get("created_at"))
        if active
        else None,
        "has_legacy_trusted_device": has_legacy,
        "migration_required": has_legacy and active is None,
        "history": history,
    }
