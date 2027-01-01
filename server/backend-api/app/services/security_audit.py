"""Append-oriented MongoDB persistence service for attendance security events.

Issue #642 (Stage 2.2.3): Provides:
- Dedicated stable idempotency HMAC key (`SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY`)
  independent of rotatable pseudonymization keys (`SECURITY_AUDIT_HMAC_KEY` /
  `SECURITY_AUDIT_HMAC_KEY_VERSION`), eliminating the mixed-version worker race.
- Rotatable domain-separated HMAC-SHA256 digest generation (`hmac_digest`) for
  pseudonymizing device credentials, nonces, and auth session references.
- Unambiguous canonical JSON serialization `{"idempotency_key": ..., "source": ...}`
  for `compute_idempotency_fingerprint(...)`.
- Historical idempotency compatibility checking retained keys in
  `SECURITY_AUDIT_HMAC_PREVIOUS_KEYS` across documented legacy formats:
  1. Stage 2.2.1 canonical format: `"{ver}:idempotency:{canonical_json}"`
  2. Stage 2.2 legacy format: `"{ver}:idempotency:{source}:{event_type}:{raw_key}"`
- Semantic payload fingerprinting (`compute_semantic_fingerprint`) preserving
  `occurred_at` and `event_type` while excluding `event_id`, `recorded_at`,
  `correlation_id`, and idempotency fields.
- Fail-closed index-readiness verification before writes.
- Strict `DuplicateKeyError` classification by MongoDB `keyPattern` / index name.
- Server-owned `recorded_at` and server-owned `correlation_id`.

Migration, Cutover & Rollback Policy:
- Changing `SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY` is NOT a zero-downtime rolling
  operation; it requires a coordinated migration.
- Cutover from legacy versioned idempotency fingerprints to the stable scheme:
  1. Confirm producer status and existing `attendance_security_events` records.
  2. Configure `SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY` and retained legacy keys
     in `SECURITY_AUDIT_HMAC_PREVIOUS_KEYS` on all instances.
  3. Drain all old workers still writing version-dependent fingerprints.
  4. Verify zero old writers remain, then start/activate new workers.
- Rollback: Do NOT allow old workers using version-dependent fingerprints to
  resume writing alongside new workers after cutover without an explicit
  coordinated rollback (draining new writers first), as mixed writers would
  bypass the `(source, idempotency_fingerprint)` unique index.
"""

from __future__ import annotations

from datetime import datetime, timezone
import asyncio
import hashlib
import hmac
import json
import os
from typing import Optional
import uuid

from pydantic import BaseModel, ConfigDict
from pymongo.errors import DuplicateKeyError, PyMongoError
import structlog

from ..core import config
from ..db.indexes import (
    is_security_event_indexes_ready,
    verify_security_event_indexes,
)
from ..middleware.correlation import get_security_correlation_id
from ..schemas.attendance_security_event import (
    ConfidenceBucket,
    EVENT_CATEGORY_MAP,
    SecurityActorRole,
    SecurityActorType,
    SecurityEventCreate,
    SecurityEventMetadata,
    SecurityEventOutcome,
    SecurityEventRecord,
    SecurityEventType,
    SecurityReasonCode,
    VerificationMethod,
    normalize_security_event,
)

logger = structlog.get_logger(__name__)

SECURITY_EVENTS_COLLECTION = "attendance_security_events"
MIN_HMAC_KEY_LENGTH = 32
STABLE_IDEMPOTENCY_KEY_VERSION = "stable"
AUDIT_WRITE_TIMEOUT_SECONDS = 1.0


class SecurityAuditError(Exception):
    """Base error for security-audit persistence and configuration failures."""


class SecurityAuditConfigError(SecurityAuditError):
    """Raised when required HMAC configuration is missing or below minimum strength."""


class SecurityAuditConflictError(SecurityAuditError):
    """Raised when an idempotency fingerprint is reused for a different payload."""


class SecurityEventAppendResult(BaseModel):
    """Outcome of appending (or idempotently replaying) a security event."""

    model_config = ConfigDict(frozen=True)

    event_id: str
    replayed: bool
    occurred_at: datetime
    recorded_at: datetime
    correlation_id: Optional[str] = None
    idempotency_fingerprint: Optional[str] = None
    idempotency_key_version: Optional[str] = None


def _validate_hmac_key_material(raw_key: object, label: str) -> bytes:
    if not isinstance(raw_key, str) or not raw_key.strip():
        raise SecurityAuditConfigError(f"{label} is not configured")
    if len(raw_key.strip()) < MIN_HMAC_KEY_LENGTH:
        raise SecurityAuditConfigError(
            f"{label} must be at least {MIN_HMAC_KEY_LENGTH} characters"
        )
    return raw_key.encode("utf-8")


def _resolve_idempotency_hmac_key() -> bytes:
    """Resolve and validate the dedicated stable idempotency HMAC key."""
    raw_key = (
        os.getenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY")
        or config.SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY
    )
    return _validate_hmac_key_material(raw_key, "SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY")


def _resolve_hmac_config(
    hmac_key: Optional[str] = None,
    key_version: Optional[str] = None,
) -> tuple[bytes, str]:
    """Resolve rotatable pseudonymization HMAC key and version."""
    raw_key = (
        hmac_key
        if hmac_key is not None
        else (os.getenv("SECURITY_AUDIT_HMAC_KEY") or config.SECURITY_AUDIT_HMAC_KEY)
    )
    key_bytes = _validate_hmac_key_material(raw_key, "SECURITY_AUDIT_HMAC_KEY")

    resolved_version = (
        key_version
        if key_version is not None
        else (
            os.getenv("SECURITY_AUDIT_HMAC_KEY_VERSION")
            or config.SECURITY_AUDIT_HMAC_KEY_VERSION
            or "v1"
        )
    )
    if not isinstance(resolved_version, str) or not resolved_version.strip():
        raise SecurityAuditConfigError(
            "SECURITY_AUDIT_HMAC_KEY_VERSION must be a non-empty string"
        )

    return key_bytes, resolved_version.strip()


def _resolve_previous_hmac_keys() -> dict[str, bytes]:
    """Parse retained historical HMAC keys from SECURITY_AUDIT_HMAC_PREVIOUS_KEYS."""
    raw_prev = os.getenv("SECURITY_AUDIT_HMAC_PREVIOUS_KEYS")
    if raw_prev is None:
        raw_prev = config.SECURITY_AUDIT_HMAC_PREVIOUS_KEYS
    if not isinstance(raw_prev, str) or not raw_prev.strip():
        return {}

    text = raw_prev.strip()
    parsed: dict[str, str] = {}
    if text.startswith("{"):
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SecurityAuditConfigError(
                "SECURITY_AUDIT_HMAC_PREVIOUS_KEYS must be valid JSON"
            ) from exc
        if not isinstance(loaded, dict):
            raise SecurityAuditConfigError(
                "SECURITY_AUDIT_HMAC_PREVIOUS_KEYS JSON must be an object"
            )
        for ver, key_val in loaded.items():
            if not isinstance(ver, str) or not ver.strip():
                raise SecurityAuditConfigError(
                    "Historical HMAC key version must be a non-empty string"
                )
            parsed[ver.strip()] = key_val
    else:
        for entry in text.split(","):
            item = entry.strip()
            if not item:
                continue
            if ":" not in item:
                raise SecurityAuditConfigError(
                    "SECURITY_AUDIT_HMAC_PREVIOUS_KEYS entries must use version:key"
                )
            ver, key_val = item.split(":", 1)
            if not ver.strip():
                raise SecurityAuditConfigError(
                    "Historical HMAC key version must be a non-empty string"
                )
            parsed[ver.strip()] = key_val

    return {
        ver: _validate_hmac_key_material(
            key_val, f"SECURITY_AUDIT_HMAC_PREVIOUS_KEYS[{ver}]"
        )
        for ver, key_val in parsed.items()
    }


def hmac_digest(
    value: str,
    *,
    purpose: str = "generic",
    hmac_key: Optional[str] = None,
    key_version: Optional[str] = None,
) -> str:
    """Compute a domain-separated HMAC-SHA256 hex digest for pseudonymization."""
    if not isinstance(value, str) or not value:
        raise ValueError("value must be a non-empty string")
    if not isinstance(purpose, str) or not purpose:
        raise ValueError("purpose must be a non-empty string")

    key_bytes, resolved_version = _resolve_hmac_config(
        hmac_key=hmac_key,
        key_version=key_version,
    )
    message = f"{resolved_version}:{purpose}:{value}".encode("utf-8")
    return hmac.new(key_bytes, message, hashlib.sha256).hexdigest()


def _canonical_idempotency_payload(source: str, raw_idempotency_key: str) -> str:
    return json.dumps(
        {"source": source, "idempotency_key": raw_idempotency_key},
        sort_keys=True,
        separators=(",", ":"),
    )


def compute_idempotency_fingerprint(
    *,
    source: str,
    raw_idempotency_key: str,
) -> tuple[str, str]:
    """Compute a stable producer-scoped HMAC-SHA256 fingerprint.

    Uses `SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY` independently of rotatable
    pseudonymization key versions so all workers produce the identical digest
    for a given `(source, raw_idempotency_key)`.
    """
    if not isinstance(source, str) or not source:
        raise ValueError("source must be a non-empty string")
    if not isinstance(raw_idempotency_key, str) or not raw_idempotency_key:
        raise ValueError("raw_idempotency_key must be a non-empty string")

    key_bytes = _resolve_idempotency_hmac_key()
    canonical_input = _canonical_idempotency_payload(source, raw_idempotency_key)
    message = f"{STABLE_IDEMPOTENCY_KEY_VERSION}:idempotency:{canonical_input}".encode(
        "utf-8"
    )
    digest = hmac.new(key_bytes, message, hashlib.sha256).hexdigest()
    return digest, STABLE_IDEMPOTENCY_KEY_VERSION


def _compute_legacy_idempotency_fingerprints(
    *,
    source: str,
    raw_idempotency_key: str,
) -> list[str]:
    """Compute candidate legacy idempotency fingerprints from retained historical keys.

    Supports both documented legacy formats:
    - Stage 2.2.1 canonical format: `{ver}:idempotency:{canonical_json}`
    - Stage 2.2 legacy format: `{ver}:idempotency:{source}:{event_type}:{raw_key}`
      evaluated across all `SecurityEventType` values so reusing a key with a
      different `event_type` still detects the historical record and raises
      `SecurityAuditConflictError`.
    """
    previous_keys = _resolve_previous_hmac_keys()
    if not previous_keys:
        return []

    canonical_input = _canonical_idempotency_payload(source, raw_idempotency_key)
    fps: list[str] = []
    for ver, key_bytes in previous_keys.items():
        msg_canonical = f"{ver}:idempotency:{canonical_input}".encode("utf-8")
        fps.append(hmac.new(key_bytes, msg_canonical, hashlib.sha256).hexdigest())
        for event_type in SecurityEventType:
            legacy_concat = f"{source}:{event_type.value}:{raw_idempotency_key}"
            msg_legacy = f"{ver}:idempotency:{legacy_concat}".encode("utf-8")
            fps.append(hmac.new(key_bytes, msg_legacy, hashlib.sha256).hexdigest())
    return fps


def compute_semantic_fingerprint(record: SecurityEventRecord) -> str:
    """Compute a deterministic SHA-256 fingerprint of immutable event semantics.

    Includes `occurred_at` and `event_type`; excludes `event_id`, `recorded_at`,
    `correlation_id`, and idempotency fields so safe retries produce an
    identical semantic fingerprint.
    """
    utc_occurred = record.occurred_at.astimezone(timezone.utc)
    # MongoDB BSON Date stores millisecond precision; truncate sub-ms
    # microseconds so round-tripped timestamps produce identical fingerprints.
    utc_occurred_ms = utc_occurred.replace(
        microsecond=(utc_occurred.microsecond // 1000) * 1000
    )
    semantic_payload = {
        "schema_version": record.schema_version,
        "event_type": record.event_type.value,
        "category": record.category.value,
        "outcome_status": record.outcome_status.value,
        "reason_code": record.reason_code.value,
        "source": record.source,
        "occurred_at": utc_occurred_ms.isoformat(),
        "actor_type": record.actor_type.value,
        "actor_role": record.actor_role.value if record.actor_role else None,
        "actor_id": record.actor_id,
        "student_id": record.student_id,
        "institution_id": record.institution_id,
        "subject_id": record.subject_id,
        "attendance_session_id": record.attendance_session_id,
        "auth_session_id_hmac": record.auth_session_id_hmac,
        "attendance_id": record.attendance_id,
        "metadata": record.metadata.model_dump(mode="json", exclude_none=True),
    }
    canonical = json.dumps(semantic_payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _classify_duplicate_key_error(exc: DuplicateKeyError) -> str:
    """Inspect MongoDB DuplicateKeyError details to identify the violated index."""
    details = getattr(exc, "details", None)
    if not isinstance(details, dict):
        return "unknown"

    key_pattern = details.get("keyPattern")
    if isinstance(key_pattern, dict):
        keys = set(key_pattern.keys())
        if keys == {"source", "idempotency_fingerprint"}:
            return "idempotency"
        if keys == {"event_id"}:
            return "event_id"

    errmsg = str(details.get("errmsg", ""))
    if "idx_sec_source_idempotency_unique" in errmsg:
        return "idempotency"
    if "idx_sec_event_id_unique" in errmsg:
        return "event_id"

    return "unknown"


async def _ensure_security_indexes_ready(db) -> None:
    if is_security_event_indexes_ready(db):
        return
    try:
        await verify_security_event_indexes(db)
    except Exception as exc:
        logger.error(
            "security_audit_indexes_not_ready",
            error_type=type(exc).__name__,
        )
        raise SecurityAuditError(
            "Security event unique indexes are not verified ready"
        ) from exc


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_mongo_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _replay_or_conflict(
    existing: dict,
    *,
    record: SecurityEventRecord,
    semantic_fingerprint: str,
    occurred_at_omitted: bool,
) -> SecurityEventAppendResult:
    existing_occurred = existing.get("occurred_at")
    if occurred_at_omitted and isinstance(existing_occurred, datetime):
        norm_occurred = _normalize_mongo_utc(existing_occurred)
        comparison_fingerprint = compute_semantic_fingerprint(
            record.model_copy(update={"occurred_at": norm_occurred})
        )
    else:
        comparison_fingerprint = semantic_fingerprint

    if existing.get("semantic_fingerprint") != comparison_fingerprint:
        logger.warning(
            "security_audit_idempotency_conflict",
            source=record.source,
            event_type=record.event_type.value,
            existing_event_id=existing.get("event_id"),
        )
        raise SecurityAuditConflictError(
            "Idempotency key reused for a semantically different security event"
        )

    out_occurred = (
        _normalize_mongo_utc(existing_occurred)
        if isinstance(existing_occurred, datetime)
        else existing["occurred_at"]
    )
    raw_recorded = existing.get("recorded_at") or out_occurred
    out_recorded = (
        _normalize_mongo_utc(raw_recorded)
        if isinstance(raw_recorded, datetime)
        else raw_recorded
    )

    return SecurityEventAppendResult(
        event_id=existing["event_id"],
        replayed=True,
        occurred_at=out_occurred,
        recorded_at=out_recorded,
        correlation_id=existing.get("correlation_id"),
        idempotency_fingerprint=existing.get("idempotency_fingerprint"),
        idempotency_key_version=existing.get("idempotency_key_version"),
    )


async def append_security_event(
    db,
    payload: SecurityEventCreate,
    *,
    server_correlation_id: Optional[str] = None,
) -> SecurityEventAppendResult:
    """Append a validated security event to `attendance_security_events`.

    - Fails closed if required unique indexes are not verified ready.
    - Preserves validated producer-supplied `occurred_at` (falling back
      explicitly to `recorded_at` only when omitted) and generates a separate
      server-owned UTC `recorded_at`.
    - Uses only trusted server correlation IDs (`server_correlation_id`,
      middleware-bound `security_correlation_id`, or a fresh server UUIDv4),
      never caller-supplied `payload.correlation_id`.
    - Computes stable producer-scoped `idempotency_fingerprint` over canonical
      JSON `(source, idempotency_key)` using `SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY`.
    - Checks retained historical HMAC key versions/formats for replay/conflict
      before inserting under the stable scheme.
    - Classifies `DuplicateKeyError` strictly by violated index metadata.
    """
    await _ensure_security_indexes_ready(db)

    if not isinstance(payload, SecurityEventCreate):
        payload = SecurityEventCreate.model_validate(payload)

    server_recorded_at = _utc_now()
    resolved_correlation_id = (
        server_correlation_id or get_security_correlation_id() or str(uuid.uuid4())
    )

    idempotency_fingerprint: Optional[str] = None
    idempotency_key_version: Optional[str] = None
    legacy_fps: list[str] = []
    if payload.idempotency_key is not None:
        idempotency_fingerprint, idempotency_key_version = (
            compute_idempotency_fingerprint(
                source=payload.source,
                raw_idempotency_key=payload.idempotency_key,
            )
        )
        legacy_fps = _compute_legacy_idempotency_fingerprints(
            source=payload.source,
            raw_idempotency_key=payload.idempotency_key,
        )

    record = normalize_security_event(
        payload,
        server_correlation_id=resolved_correlation_id,
        recorded_at=server_recorded_at,
        idempotency_fingerprint=idempotency_fingerprint,
        idempotency_key_version=idempotency_key_version,
    )
    semantic_fingerprint = compute_semantic_fingerprint(record)
    record = record.model_copy(update={"semantic_fingerprint": semantic_fingerprint})
    doc = record.to_mongo_doc()

    collection = db[SECURITY_EVENTS_COLLECTION]

    if legacy_fps:
        existing_legacy = await collection.find_one(
            {
                "source": record.source,
                "idempotency_fingerprint": {"$in": legacy_fps},
            }
        )
        if existing_legacy is not None:
            return _replay_or_conflict(
                existing_legacy,
                record=record,
                semantic_fingerprint=semantic_fingerprint,
                occurred_at_omitted=(payload.occurred_at is None),
            )

    try:
        await collection.insert_one(doc)
    except DuplicateKeyError as exc:
        dup_kind = _classify_duplicate_key_error(exc)
        if dup_kind != "idempotency" or idempotency_fingerprint is None:
            logger.error(
                "security_audit_unexpected_duplicate_key",
                source=record.source,
                event_type=record.event_type.value,
                event_id=record.event_id,
                duplicate_kind=dup_kind,
            )
            raise SecurityAuditError(
                "Duplicate key error while persisting security event"
            ) from exc

        existing = await collection.find_one(
            {
                "source": record.source,
                "idempotency_fingerprint": idempotency_fingerprint,
            }
        )
        if existing is None:
            logger.error(
                "security_audit_duplicate_lookup_missing",
                source=record.source,
                event_type=record.event_type.value,
            )
            raise SecurityAuditError(
                "Duplicate key detected but existing event could not be retrieved"
            ) from exc

        return _replay_or_conflict(
            existing,
            record=record,
            semantic_fingerprint=semantic_fingerprint,
            occurred_at_omitted=(payload.occurred_at is None),
        )
    except PyMongoError as exc:
        logger.error(
            "security_audit_insert_failed",
            source=record.source,
            event_type=record.event_type.value,
            error_type=type(exc).__name__,
        )
        raise SecurityAuditError("Failed to persist security event") from exc

    return SecurityEventAppendResult(
        event_id=record.event_id,
        replayed=False,
        occurred_at=record.occurred_at,
        recorded_at=record.recorded_at,
        correlation_id=record.correlation_id,
        idempotency_fingerprint=record.idempotency_fingerprint,
        idempotency_key_version=record.idempotency_key_version,
    )


async def emit_face_liveness_security_event(
    db,
    *,
    event_type: SecurityEventType,
    reason_code: SecurityReasonCode,
    source: str,
    actor_id: Optional[str] = None,
    actor_role: Optional[SecurityActorRole] = None,
    subject_id: Optional[str] = None,
    attendance_session_id: Optional[str] = None,
    liveness_passed: Optional[bool] = None,
    confidence_bucket: Optional[ConfidenceBucket] = None,
) -> None:
    """Best-effort emission for face/liveness security outcomes; never raises."""
    try:
        resolved_actor_role = actor_role if actor_id else None
        payload = SecurityEventCreate(
            event_type=event_type,
            category=EVENT_CATEGORY_MAP[event_type],
            outcome_status=SecurityEventOutcome.REJECTED,
            reason_code=reason_code,
            source=source,
            actor_type=(
                SecurityActorType.USER if actor_id else SecurityActorType.SYSTEM
            ),
            actor_role=resolved_actor_role,
            actor_id=actor_id,
            subject_id=subject_id,
            attendance_session_id=attendance_session_id,
            metadata=SecurityEventMetadata(
                verification_method=VerificationMethod.FACE,
                liveness_passed=liveness_passed,
                confidence_bucket=confidence_bucket,
            ),
        )
        await asyncio.wait_for(
            append_security_event(db, payload),
            timeout=AUDIT_WRITE_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.warning(
            "face_liveness_security_audit_failed",
            event_type=event_type.value,
            reason_code=reason_code.value,
            error_type=type(exc).__name__,
        )


async def emit_fallback_security_event(
    db,
    *,
    event_type: SecurityEventType,
    reason_code: SecurityReasonCode,
    outcome_status: SecurityEventOutcome,
    source: str,
    actor_id: Optional[str] = None,
    actor_role: Optional[SecurityActorRole] = None,
    student_id: Optional[str] = None,
    subject_id: Optional[str] = None,
    attendance_session_id: Optional[str] = None,
    attendance_id: Optional[str] = None,
    fallback_method: str = "qr_fallback",
    verification_method: Optional[VerificationMethod] = None,
    idempotency_key: Optional[str] = None,
) -> None:
    """Best-effort emission for technical fallback decisions; never raises."""
    try:
        resolved_actor_role = actor_role if actor_id else None
        payload = SecurityEventCreate(
            event_type=event_type,
            category=EVENT_CATEGORY_MAP[event_type],
            outcome_status=outcome_status,
            reason_code=reason_code,
            source=source,
            actor_type=(
                SecurityActorType.USER if actor_id else SecurityActorType.SYSTEM
            ),
            actor_role=resolved_actor_role,
            actor_id=actor_id,
            student_id=student_id,
            subject_id=subject_id,
            attendance_session_id=attendance_session_id,
            attendance_id=attendance_id,
            idempotency_key=idempotency_key,
            metadata=SecurityEventMetadata(
                fallback_method=fallback_method,
                verification_method=verification_method,
            ),
        )
        await asyncio.wait_for(
            append_security_event(db, payload),
            timeout=AUDIT_WRITE_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.warning(
            "fallback_security_audit_failed",
            event_type=event_type.value,
            reason_code=reason_code.value,
            error_type=type(exc).__name__,
        )
