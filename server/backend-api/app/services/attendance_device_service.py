"""Exclusive attendance-device credential lifecycle (issue #638).

One student may have at most one *active* WebAuthn credential for QR
attendance.  A credential id may belong to only one student, ever: a
revoked credential can be re-activated by its original owner but can
never be claimed by another account.

The invariants are enforced by MongoDB unique/partial indexes (see
``app.db.indexes``) rather than by check-then-insert alone, so concurrent
enrollment attempts cannot both win:

* unique ``credential_id_hash`` across all credentials;
* partial unique ``user_id`` where ``status == "active"``;
* partial unique ``user_id`` where ``status == "pending"`` (an in-flight
  enrollment/replacement claim).

Replacement is staged as ``pending`` first, the previous credential is
revoked, and only then is the replacement activated.  If activation
fails the staged credential is removed, so a failed attempt never leaves
two active credentials.  Legacy documents written before this lifecycle
have no ``status`` and are treated as active; they are revoked (never
deleted) on replacement and ``trusted_device_id`` is left untouched.

Audit records store only a SHA-256 hash of the credential id, never the
credential id, public key, or any reusable secret.

Synced passkeys: a WebAuthn credential may be synced across a user's
devices by their platform account, and user verification proves local
unlock (biometric/PIN), not possession of one specific physical phone.
This lifecycle therefore proves exclusive *credential* ownership, not
hardware binding.  See docs/attendance-device-lifecycle.md.
"""

import hashlib
import logging
from datetime import datetime, timezone

from pymongo.errors import DuplicateKeyError
from pymongo import ReturnDocument

logger = logging.getLogger(__name__)

ACTIVE = "active"
PENDING = "pending"
REVOKED = "revoked"


class AttendanceDeviceConflict(Exception):
    """The request would violate one-active / one-owner exclusivity."""


class RecoveryVerificationRequired(Exception):
    """Replacement/revocation needs the email recovery OTP first."""


def credential_id_hash(credential_id):
    if isinstance(credential_id, str):
        credential_id = credential_id.encode()
    return hashlib.sha256(credential_id).hexdigest()


def _now():
    return datetime.now(timezone.utc)


def _is_active(doc):
    # Legacy documents have no status field and remain readable/active.
    return doc is not None and doc.get("status", ACTIVE) == ACTIVE


async def get_active_credential(db, user_id):
    cursor = db.webauthn_credentials.find(
        {"user_id": user_id, "status": {"$nin": [REVOKED, PENDING]}}
    ).sort("created_at", 1)
    async for doc in cursor:
        if _is_active(doc):
            return doc
    return None


async def _audit(db, event, user_id, cred_hash, previous_hash=None, reason=None):
    await db.attendance_device_audit.insert_one(
        {
            "event": event,
            "user_id": user_id,
            "credential_id_hash": cred_hash,
            "previous_credential_id_hash": previous_hash,
            "reason": reason,
            "created_at": _now(),
        }
    )


async def enroll_or_replace(db, user_id, verification, recovery_verified=False):
    """Activate ``verification`` as the user's only attendance credential.

    ``verification`` is the result of ``verify_registration_response``.
    Raises AttendanceDeviceConflict / RecoveryVerificationRequired.
    Returns a sanitized status dict (no credential material).
    """
    cred_hash = credential_id_hash(verification.credential_id)
    existing = await db.webauthn_credentials.find_one(
        {"credential_id_hash": cred_hash}
    )
    if existing is None:
        # Legacy rows may not have the hash backfilled yet.
        existing = await db.webauthn_credentials.find_one(
            {"credential_id": verification.credential_id}
        )
    if existing is not None and existing.get("user_id") != user_id:
        raise AttendanceDeviceConflict(
            "This credential is already registered to another account."
        )

    active = await get_active_credential(db, user_id)
    if active is not None:
        active_hash = active.get("credential_id_hash") or credential_id_hash(
            active["credential_id"]
        )
        if active_hash == cred_hash:
            return await get_status(db, user_id)
        if not recovery_verified:
            raise RecoveryVerificationRequired(
                "An active attendance device already exists. Complete the "
                "recovery verification to replace it."
            )
    else:
        active_hash = None

    staged = {
        "user_id": user_id,
        "credential_id": verification.credential_id,
        "credential_id_hash": cred_hash,
        "public_key": verification.credential_public_key,
        "sign_count": verification.sign_count,
        "status": PENDING,
        "updated_at": _now(),
    }
    staged_id = None
    try:
        if existing is not None:
            # Re-activation of the owner's own revoked credential.
            claimed = await db.webauthn_credentials.find_one_and_update(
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
            result = await db.webauthn_credentials.insert_one(staged)
            staged_id = result.inserted_id
    except DuplicateKeyError as exc:
        raise AttendanceDeviceConflict(
            "This credential is already registered, or another enrollment "
            "is already in progress."
        ) from exc

    try:
        if active is not None:
            revoked = await db.webauthn_credentials.find_one_and_update(
                {
                    "_id": active["_id"],
                    "status": {"$nin": [REVOKED, PENDING]},
                },
                {
                    "$set": {
                        "status": REVOKED,
                        "revoked_at": _now(),
                        "revoke_reason": "replaced",
                        "credential_id_hash": active_hash,
                        "updated_at": _now(),
                    }
                },
                return_document=ReturnDocument.AFTER,
            )
            if revoked is None:
                raise AttendanceDeviceConflict(
                    "Active credential changed concurrently; retry enrollment."
                )
            await _audit(db, "revoked", user_id, active_hash, reason="replaced")

        activated = await db.webauthn_credentials.find_one_and_update(
            {"_id": staged_id, "status": PENDING},
            {"$set": {"status": ACTIVE, "activated_at": _now(), "updated_at": _now()}},
            return_document=ReturnDocument.AFTER,
        )
        if activated is None:
            raise AttendanceDeviceConflict(
                "Credential state changed concurrently; retry enrollment."
            )
    except Exception:
        # Never leave a staged claim behind; the previously active
        # credential (if any) has either not been revoked yet or is
        # recorded in the audit trail.
        await db.webauthn_credentials.delete_one(
            {"_id": staged_id, "status": PENDING}
        )
        raise

    await _audit(
        db,
        "replaced" if active is not None else "enrolled",
        user_id,
        cred_hash,
        previous_hash=active_hash,
    )
    # Non-destructive migration marker: trusted_device_id stays readable.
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


async def revoke_active(db, user_id, recovery_verified=False, reason="user_revoked"):
    active = await get_active_credential(db, user_id)
    if active is None:
        return await get_status(db, user_id)
    if not recovery_verified:
        raise RecoveryVerificationRequired(
            "Complete the recovery verification to revoke this device."
        )
    active_hash = active.get("credential_id_hash") or credential_id_hash(
        active["credential_id"]
    )
    revoked = await db.webauthn_credentials.find_one_and_update(
        {"_id": active["_id"], "status": {"$nin": [REVOKED, PENDING]}},
        {
            "$set": {
                "status": REVOKED,
                "revoked_at": _now(),
                "revoke_reason": reason,
                "credential_id_hash": active_hash,
                "updated_at": _now(),
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    if revoked is None:
        raise AttendanceDeviceConflict(
            "Active credential changed concurrently; retry revocation."
        )
    await _audit(db, "revoked", user_id, active_hash, reason=reason)
    await db.users.update_one(
        {"_id": user_id}, {"$unset": {"attendance_credential_hash": ""}}
    )
    return await get_status(db, user_id)


async def get_status(db, user_id):
    active = await get_active_credential(db, user_id)
    user = await db.users.find_one({"_id": user_id}) or {}
    history = []
    cursor = db.attendance_device_audit.find({"user_id": user_id}).sort(
        "created_at", -1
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
    active_hash = None
    if active is not None:
        active_hash = active.get("credential_id_hash") or credential_id_hash(
            active["credential_id"]
        )
    has_legacy = bool(user.get("trusted_device_id"))
    return {
        "has_active_device": active is not None,
        "status": ACTIVE if active is not None else "none",
        "credential_fingerprint": active_hash[:12] if active_hash else None,
        "enrolled_at": active.get("activated_at") or active.get("created_at")
        if active
        else None,
        "has_legacy_trusted_device": has_legacy,
        "migration_required": has_legacy and active is None,
        "history": history,
    }
