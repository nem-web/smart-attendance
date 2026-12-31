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
import secrets
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from pydantic import ValidationError
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
import structlog

from app.middleware.correlation import get_security_correlation_id
from app.schemas.attendance_security_event import (
    SecurityActorRole,
    SecurityActorType,
    SecurityEventCategory,
    SecurityEventCreate,
    SecurityEventMetadata,
    SecurityEventOutcome,
    SecurityEventType,
    SecurityReasonCode,
    VerificationMethod,
)
from app.services.security_audit import (
    SecurityAuditError,
    append_security_event,
    hmac_digest,
)

logger = logging.getLogger(__name__)
audit_logger = structlog.get_logger(__name__)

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
    created_at = _now()
    doc = {
        "event": event,
        "user_id": user_id,
        "credential_id_hash": cred_hash,
        "previous_credential_id_hash": previous_hash,
        "reason": reason,
        "created_at": created_at,
    }
    if event in ("enrolled", "replaced", "revoked"):
        doc["security_event_retry_count"] = 0
        corr_id = get_security_correlation_id()
        if corr_id:
            doc["security_correlation_id"] = corr_id
        try:
            doc["security_event_credential_hmac"] = hmac_digest(
                cred_hash, purpose="device_credential"
            )
            if previous_hash:
                doc["security_event_prev_credential_hmac"] = hmac_digest(
                    previous_hash, purpose="device_credential"
                )
        except SecurityAuditError:
            pass
    res = await db[AUDIT].insert_one(doc)
    return str(res.inserted_id), created_at


def _build_device_lifecycle_event(
    *,
    audit_event: str,
    audit_id: str,
    occurred_at: datetime,
    user_id,
    cred_hash: str,
    previous_hash: str | None = None,
    actor_role: SecurityActorRole = SecurityActorRole.STUDENT,
    cred_hmac_override: str | None = None,
    prev_hmac_override: str | None = None,
) -> SecurityEventCreate | None:
    if audit_event == "enrolled":
        event_type = SecurityEventType.DEVICE_REGISTERED
        reason_code = SecurityReasonCode.DEVICE_ENROLLED
    elif audit_event == "replaced":
        event_type = SecurityEventType.DEVICE_REPLACED
        reason_code = SecurityReasonCode.DEVICE_REPLACED
    elif audit_event == "revoked":
        event_type = SecurityEventType.DEVICE_REVOKED
        reason_code = SecurityReasonCode.DEVICE_REVOKED
    else:
        return None

    cred_hmac = cred_hmac_override or hmac_digest(
        cred_hash, purpose="device_credential"
    )
    prev_hmac = prev_hmac_override or (
        hmac_digest(previous_hash, purpose="device_credential")
        if previous_hash
        else None
    )
    uid_str = str(user_id)
    return SecurityEventCreate(
        event_type=event_type,
        category=SecurityEventCategory.LIFECYCLE,
        outcome_status=SecurityEventOutcome.SUCCEEDED,
        reason_code=reason_code,
        source="attendance_device_service",
        occurred_at=occurred_at,
        actor_type=SecurityActorType.USER,
        actor_role=actor_role,
        actor_id=uid_str,
        student_id=uid_str,
        idempotency_key=f"device:{audit_event}:{audit_id}",
        metadata=SecurityEventMetadata(
            credential_id_hmac=cred_hmac,
            previous_credential_id_hmac=prev_hmac,
            verification_method=VerificationMethod.WEBAUTHN,
        ),
    )


async def _emit_device_lifecycle_security_event(
    db,
    *,
    audit_event: str,
    audit_id: str,
    occurred_at: datetime,
    user_id,
    cred_hash: str,
    previous_hash: str | None = None,
    actor_role: SecurityActorRole = SecurityActorRole.STUDENT,
) -> None:
    """Best-effort bridge to `attendance_security_events`.

    Never rolls back device revocation/enrollment; on failure, marks the
    legacy audit document so `reconcile_pending_device_security_events()` can
    replay it idempotently with the same `audit_id`.
    """
    try:
        payload = _build_device_lifecycle_event(
            audit_event=audit_event,
            audit_id=audit_id,
            occurred_at=occurred_at,
            user_id=user_id,
            cred_hash=cred_hash,
            previous_hash=previous_hash,
            actor_role=actor_role,
        )
        if payload is None:
            return
        result = await append_security_event(db, payload)
        try:
            await db[AUDIT].update_one(
                {
                    "_id": ObjectId(audit_id)
                    if ObjectId.is_valid(audit_id)
                    else audit_id
                },
                {
                    "$set": {
                        "security_event_synced": True,
                        "security_event_id": result.event_id,
                        "security_event_synced_at": _now(),
                    },
                    "$unset": {
                        "security_event_sync_failed": "",
                        "security_event_sync_error": "",
                    },
                },
            )
        except Exception as mark_exc:
            audit_logger.warning(
                "device_security_audit_mark_synced_failed",
                audit_event=audit_event,
                error_type=type(mark_exc).__name__,
            )
    except (SecurityAuditError, Exception) as exc:
        audit_logger.error(
            "device_security_audit_bridge_failed",
            audit_event=audit_event,
            audit_id=audit_id,
            error_type=type(exc).__name__,
        )
        try:
            await db[AUDIT].update_one(
                {
                    "_id": ObjectId(audit_id)
                    if ObjectId.is_valid(audit_id)
                    else audit_id
                },
                {
                    "$set": {
                        "security_event_synced": False,
                        "security_event_sync_failed": True,
                        "security_event_sync_error": type(exc).__name__,
                    }
                },
            )
        except Exception as mark_exc:
            audit_logger.warning(
                "device_security_audit_mark_failed_update_error",
                audit_event=audit_event,
                audit_id=audit_id,
                error_type=type(mark_exc).__name__,
            )


MAX_SECURITY_EVENT_RECONCILE_RETRIES = 10
RECONCILE_BACKOFF_BASE_SECONDS = 5 * 60
RECONCILE_BACKOFF_MAX_SECONDS = 60 * 60
RECONCILE_BACKOFF_JITTER_PERCENT = 20


class _InvalidDeviceAuditRecordError(ValueError):
    """Stored legacy device audit record is permanently malformed or unsupported."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def _compute_reconcile_backoff(retry_count: int) -> timedelta:
    """Compute capped exponential backoff with jitter (never exceeding max delay)."""
    exponent = min(max(retry_count - 1, 0), 4)
    base_delay = min(
        RECONCILE_BACKOFF_MAX_SECONDS,
        RECONCILE_BACKOFF_BASE_SECONDS * (2**exponent),
    )
    jitter_fraction = secrets.randbelow(RECONCILE_BACKOFF_JITTER_PERCENT + 1) / 100.0
    delay_seconds = max(1.0, base_delay * (1.0 - jitter_fraction))
    return timedelta(seconds=min(RECONCILE_BACKOFF_MAX_SECONDS, delay_seconds))


def _validate_and_build_device_lifecycle_event(doc: dict) -> SecurityEventCreate:
    """Validate stored legacy audit fields and build a SecurityEventCreate payload."""
    if not isinstance(doc, dict):
        raise _InvalidDeviceAuditRecordError(
            "malformed_outbox_record", "Audit record must be a mapping"
        )
    audit_id = doc.get("_id")
    if audit_id is None or not str(audit_id).strip():
        raise _InvalidDeviceAuditRecordError(
            "missing_mandatory_fields", "Audit record is missing _id"
        )

    audit_event = doc.get("event")
    if audit_event not in ("enrolled", "replaced", "revoked"):
        raise _InvalidDeviceAuditRecordError(
            "unsupported_event_type", "Unsupported device audit event type"
        )

    user_id = doc.get("user_id")
    if user_id is None or not str(user_id).strip():
        raise _InvalidDeviceAuditRecordError(
            "missing_mandatory_fields", "Audit record is missing user_id"
        )

    cred_hash = doc.get("credential_id_hash")
    if not isinstance(cred_hash, str) or not cred_hash.strip():
        raise _InvalidDeviceAuditRecordError(
            "missing_mandatory_fields", "Audit record is missing credential_id_hash"
        )

    previous_hash = doc.get("previous_credential_id_hash")
    if previous_hash is not None and not isinstance(previous_hash, str):
        raise _InvalidDeviceAuditRecordError(
            "malformed_outbox_record", "previous_credential_id_hash must be a string"
        )

    raw_created_at = doc.get("created_at")
    if raw_created_at is None:
        occurred_at = _now()
    elif isinstance(raw_created_at, datetime):
        occurred_at = (
            raw_created_at.replace(tzinfo=timezone.utc)
            if raw_created_at.tzinfo is None
            else raw_created_at
        )
    else:
        raise _InvalidDeviceAuditRecordError(
            "malformed_outbox_record", "created_at must be a datetime"
        )

    try:
        payload = _build_device_lifecycle_event(
            audit_event=audit_event,
            audit_id=str(audit_id),
            occurred_at=occurred_at,
            user_id=user_id,
            cred_hash=cred_hash,
            previous_hash=previous_hash,
            cred_hmac_override=doc.get("security_event_credential_hmac"),
            prev_hmac_override=doc.get("security_event_prev_credential_hmac"),
        )
    except SecurityAuditError:
        raise
    except (ValidationError, ValueError, TypeError, KeyError) as exc:
        raise _InvalidDeviceAuditRecordError(
            "invalid_security_event_payload",
            "Audit record cannot be converted into a valid SecurityEventCreate payload",
        ) from exc

    if payload is None:
        raise _InvalidDeviceAuditRecordError(
            "unsupported_event_type", "Unsupported device audit event type"
        )
    return payload


_CLEAR_AUDIT_FAILURE_FIELDS = {
    "security_event_sync_failed": "",
    "security_event_sync_error": "",
    "security_event_next_retry_at": "",
    "security_event_retry_count": "",
    "security_event_permanently_failed": "",
    "security_event_quarantined": "",
    "security_event_quarantine_reason": "",
    "security_event_quarantine_classification": "",
    "security_event_quarantined_at": "",
}


async def reconcile_pending_device_security_events(db, limit: int = 100) -> dict:
    """Reconcile legacy `attendance_device_audit` records missing security events.

    Transient infrastructure/persistence failures remain retryable indefinitely
    with capped exponential backoff and jitter. Only structurally invalid or
    unsupported legacy records are quarantined for manual replay.
    """
    synced = 0
    failed = 0
    now = _now()
    cursor = (
        db[AUDIT]
        .find(
            {
                "event": {"$in": ["enrolled", "replaced", "revoked"]},
                "security_event_synced": {"$ne": True},
                "security_event_quarantined": {"$ne": True},
                "$or": [
                    {"security_event_next_retry_at": {"$exists": False}},
                    {"security_event_next_retry_at": {"$lte": now}},
                ],
            }
        )
        .sort([("security_event_retry_count", 1), ("created_at", 1)])
    )
    processed = 0
    async for doc in cursor:
        if processed >= limit:
            break
        processed += 1
        audit_id = str(doc["_id"])
        try:
            payload = _validate_and_build_device_lifecycle_event(doc)
            result = await append_security_event(
                db,
                payload,
                server_correlation_id=doc.get("security_correlation_id"),
            )
            await db[AUDIT].update_one(
                {"_id": doc["_id"]},
                {
                    "$set": {
                        "security_event_synced": True,
                        "security_event_id": result.event_id,
                        "security_event_synced_at": _now(),
                    },
                    "$unset": _CLEAR_AUDIT_FAILURE_FIELDS,
                },
            )
            synced += 1
        except _InvalidDeviceAuditRecordError as exc:
            failed += 1
            quarantined_at = _now()
            await db[AUDIT].update_one(
                {"_id": doc["_id"]},
                {
                    "$set": {
                        "security_event_synced": False,
                        "security_event_sync_failed": True,
                        "security_event_permanently_failed": True,
                        "security_event_quarantined": True,
                        "security_event_quarantine_reason": exc.reason,
                        "security_event_quarantine_classification": (
                            "permanent_invalid_record"
                        ),
                        "security_event_quarantined_at": quarantined_at,
                        "security_event_sync_error": type(exc).__name__,
                    }
                },
            )
            audit_logger.error(
                "device_security_audit_record_quarantined",
                audit_id=audit_id,
                reason=exc.reason,
                error_type=type(exc).__name__,
            )
        except (SecurityAuditError, Exception) as exc:
            failed += 1
            next_retries = int(doc.get("security_event_retry_count") or 0) + 1
            backoff_delta = _compute_reconcile_backoff(next_retries)
            fail_update = {
                "security_event_synced": False,
                "security_event_sync_failed": True,
                "security_event_sync_error": type(exc).__name__,
                "security_event_retry_count": next_retries,
                "security_event_next_retry_at": _now() + backoff_delta,
            }
            await db[AUDIT].update_one(
                {"_id": doc["_id"]},
                {
                    "$set": fail_update,
                    "$unset": {"security_event_permanently_failed": ""},
                },
            )
            audit_logger.error(
                "device_security_audit_reconcile_failed",
                audit_id=audit_id,
                error_type=type(exc).__name__,
                retry_count=next_retries,
            )
    return {
        "processed": processed,
        "synced": synced,
        "failed": failed,
    }


async def replay_quarantined_device_security_event(db, audit_id: str) -> dict:
    """Controlled internal replay for a quarantined `attendance_device_audit` row.

    Selects the existing record by its trusted database ID, validates its stored
    fields, preserves original timestamps/HMACs/correlation/idempotency metadata,
    and clears quarantine state only after `append_security_event` succeeds.
    """
    lookup_id = ObjectId(audit_id) if ObjectId.is_valid(audit_id) else audit_id
    doc = await db[AUDIT].find_one({"_id": lookup_id})
    if doc is None:
        raise LookupError(f"Device audit record {audit_id} not found")

    if doc.get("security_event_synced") is True and doc.get("security_event_id"):
        return {
            "audit_id": str(doc["_id"]),
            "event_id": doc["security_event_id"],
            "replayed": True,
            "already_synced": True,
        }

    payload = _validate_and_build_device_lifecycle_event(doc)
    result = await append_security_event(
        db,
        payload,
        server_correlation_id=doc.get("security_correlation_id"),
    )
    await db[AUDIT].update_one(
        {"_id": doc["_id"]},
        {
            "$set": {
                "security_event_synced": True,
                "security_event_id": result.event_id,
                "security_event_synced_at": _now(),
            },
            "$unset": _CLEAR_AUDIT_FAILURE_FIELDS,
        },
    )
    return {
        "audit_id": str(doc["_id"]),
        "event_id": result.event_id,
        "replayed": result.replayed,
        "already_synced": False,
    }


async def emit_device_auth_rejection_event(
    db,
    user_id,
    credential_id_b64: str | None = None,
    *,
    reason_override: SecurityReasonCode | None = None,
) -> None:
    """Best-effort security event for unregistered or unauthorized device attempts."""
    try:
        cred_hmac = None
        cred_doc = None
        if credential_id_b64:
            try:
                cred_hash = credential_id_hash(credential_id_b64)
                cred_hmac = hmac_digest(cred_hash, purpose="device_credential")
                cred_doc = await db[REGISTRY].find_one(
                    {"credential_id_hash": cred_hash}
                )
            except Exception:
                cred_doc = None

        active = await get_active_credential(db, user_id)
        if reason_override == SecurityReasonCode.DEVICE_MISMATCH or (
            cred_doc is not None and cred_doc.get("user_id") != user_id
        ):
            event_type = SecurityEventType.DEVICE_UNAUTHORIZED_ATTEMPT
            reason_code = SecurityReasonCode.DEVICE_MISMATCH
        elif cred_doc is not None and cred_doc.get("status") == REVOKED:
            event_type = SecurityEventType.DEVICE_UNAUTHORIZED_ATTEMPT
            reason_code = SecurityReasonCode.DEVICE_INACTIVE
        elif active is not None:
            event_type = SecurityEventType.DEVICE_UNAUTHORIZED_ATTEMPT
            reason_code = SecurityReasonCode.DEVICE_MISMATCH
        else:
            event_type = SecurityEventType.DEVICE_UNREGISTERED_ATTEMPT
            reason_code = SecurityReasonCode.DEVICE_UNREGISTERED

        uid_str = str(user_id)
        payload = SecurityEventCreate(
            event_type=event_type,
            category=SecurityEventCategory.SECURITY_REJECTION,
            outcome_status=SecurityEventOutcome.REJECTED,
            reason_code=reason_code,
            source="attendance_device_service",
            actor_type=SecurityActorType.USER,
            actor_role=SecurityActorRole.STUDENT,
            actor_id=uid_str,
            student_id=uid_str,
            metadata=SecurityEventMetadata(
                credential_id_hmac=cred_hmac,
                verification_method=VerificationMethod.WEBAUTHN,
            ),
        )
        await append_security_event(db, payload)
    except (SecurityAuditError, Exception) as exc:
        audit_logger.error(
            "device_auth_rejection_audit_failed",
            error_type=type(exc).__name__,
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
        await emit_device_auth_rejection_event(
            db,
            user_id,
            credential_id_b64,
            reason_override=SecurityReasonCode.DEVICE_MISMATCH,
        )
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
            rev_audit_id, rev_at = await _audit(
                db, "revoked", user_id, active_hash, reason="replaced"
            )
            await _emit_device_lifecycle_security_event(
                db,
                audit_event="revoked",
                audit_id=rev_audit_id,
                occurred_at=rev_at,
                user_id=user_id,
                cred_hash=active_hash,
            )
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
    audit_event = "replaced" if active is not None else "enrolled"
    audit_id, audit_at = await _audit(
        db,
        audit_event,
        user_id,
        cred_hash,
        previous_hash=active_hash,
    )
    await _emit_device_lifecycle_security_event(
        db,
        audit_event=audit_event,
        audit_id=audit_id,
        occurred_at=audit_at,
        user_id=user_id,
        cred_hash=cred_hash,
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
    rev_audit_id, rev_at = await _audit(
        db, "revoked", user_id, active["credential_id_hash"], reason=reason
    )
    await db.users.update_one(
        {"_id": user_id}, {"$unset": {"attendance_credential_hash": ""}}
    )
    await _emit_device_lifecycle_security_event(
        db,
        audit_event="revoked",
        audit_id=rev_audit_id,
        occurred_at=rev_at,
        user_id=user_id,
        cred_hash=active["credential_id_hash"],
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
