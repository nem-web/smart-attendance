"""Pydantic schemas and taxonomy for attendance security-audit events (Issue #642).

Defines:
- Controlled enums for event types, categories, outcomes, actors, and reason codes.
- Strict allowlisted metadata (`SecurityEventMetadata`) with `extra="forbid"` so
  raw tokens, secrets, biometric frames, embeddings, or arbitrary request bodies
  cannot pass validation or serialization.
- `SecurityEventCreate` (validated producer input) and `SecurityEventRecord`
  (normalized UTC persistence record with explicit `schema_version`).
"""

from datetime import datetime, timezone
from enum import Enum
import re
from typing import Dict, Literal, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = 1

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_CORRELATION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SOURCE_RE = re.compile(r"^[a-z0-9_.-]{1,64}$")
_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9:._-]{1,256}$")
_ID_REF_RE = re.compile(r"^[A-Za-z0-9:._-]{1,128}$")
_FALLBACK_METHOD_RE = re.compile(r"^[a-z0-9_]{1,32}$")


class SecurityEventType(str, Enum):
    DEVICE_REGISTERED = "device.registered"
    DEVICE_REPLACED = "device.replaced"
    DEVICE_REVOKED = "device.revoked"
    DEVICE_UNREGISTERED_ATTEMPT = "device.unregistered_attempt"
    DEVICE_UNAUTHORIZED_ATTEMPT = "device.unauthorized_attempt"

    QR_INVALID_ATTEMPT = "qr.invalid_attempt"
    QR_EXPIRED_ATTEMPT = "qr.expired_attempt"
    QR_REPLAYED_ATTEMPT = "qr.replayed_attempt"
    QR_UNAUTHORIZED_ATTEMPT = "qr.unauthorized_attempt"

    FACE_VERIFICATION_PASSED = "face.verification_passed"
    FACE_VERIFICATION_REJECTED = "face.verification_rejected"
    LIVENESS_VERIFICATION_PASSED = "liveness.verification_passed"
    LIVENESS_VERIFICATION_REJECTED = "liveness.verification_rejected"

    ML_SERVICE_UNAVAILABLE = "ml.service_unavailable"
    ML_INFERENCE_FAILED = "ml.inference_failed"
    ML_TIMEOUT = "ml.timeout"
    ML_INVALID_INPUT = "ml.invalid_input"

    FALLBACK_INITIATED = "fallback.initiated"
    FALLBACK_ACCEPTED = "fallback.accepted"
    FALLBACK_REJECTED = "fallback.rejected"
    FALLBACK_MANUAL_SELECTED = "fallback.manual_selected"

    ADMIN_SECURITY_APPROVED = "admin.security_approved"
    ADMIN_SECURITY_REJECTED = "admin.security_rejected"
    ADMIN_DEVICE_ACTION = "admin.device_action"


class SecurityEventCategory(str, Enum):
    SECURITY_REJECTION = "security_rejection"
    TECHNICAL_FAILURE = "technical_failure"
    ADMINISTRATIVE_DECISION = "administrative_decision"
    LIFECYCLE = "lifecycle"
    VERIFICATION_OUTCOME = "verification_outcome"


class SecurityEventOutcome(str, Enum):
    ATTEMPTED = "attempted"
    SUCCEEDED = "succeeded"
    REJECTED = "rejected"
    FAILED = "failed"
    FALLBACK = "fallback"


class SecurityActorType(str, Enum):
    USER = "user"
    SYSTEM = "system"
    SERVICE = "service"
    ANONYMOUS = "anonymous"


class SecurityActorRole(str, Enum):
    STUDENT = "student"
    TEACHER = "teacher"
    ADMIN = "admin"
    PARENT = "parent"


class SecurityReasonCode(str, Enum):
    DEVICE_ENROLLED = "DEVICE_ENROLLED"
    DEVICE_REPLACED = "DEVICE_REPLACED"
    DEVICE_REVOKED = "DEVICE_REVOKED"
    DEVICE_UNREGISTERED = "DEVICE_UNREGISTERED"
    DEVICE_MISMATCH = "DEVICE_MISMATCH"
    DEVICE_INACTIVE = "DEVICE_INACTIVE"

    QR_INVALID_TOKEN = "QR_INVALID_TOKEN"  # nosec B105 - fixed event reason identifier, not a token
    QR_FUTURE_TIMESTAMP = "QR_FUTURE_TIMESTAMP"
    QR_EXPIRED = "QR_EXPIRED"
    QR_NONCE_REPLAY = "QR_NONCE_REPLAY"
    QR_NOT_ENROLLED = "QR_NOT_ENROLLED"
    QR_COURSE_FORBIDDEN = "QR_COURSE_FORBIDDEN"
    QR_ACTOR_MISMATCH = "QR_ACTOR_MISMATCH"

    FACE_MATCH_CONFIDENT = "FACE_MATCH_CONFIDENT"
    FACE_MISMATCH = "FACE_MISMATCH"
    FACE_UNCERTAIN = "FACE_UNCERTAIN"
    LIVENESS_PASSED = "LIVENESS_PASSED"
    LIVENESS_SPOOF_DETECTED = "LIVENESS_SPOOF_DETECTED"

    ML_UNAVAILABLE = "ML_UNAVAILABLE"
    ML_API_KEY_MISSING = "ML_API_KEY_MISSING"
    ML_INFERENCE_ERROR = "ML_INFERENCE_ERROR"
    ML_TIMEOUT = "ML_TIMEOUT"
    ML_INVALID_IMAGE = "ML_INVALID_IMAGE"
    ML_NO_FACE = "ML_NO_FACE"
    ML_MULTIPLE_FACES = "ML_MULTIPLE_FACES"

    FALLBACK_INITIATED = "FALLBACK_INITIATED"
    FALLBACK_ACCEPTED = "FALLBACK_ACCEPTED"
    FALLBACK_REJECTED = "FALLBACK_REJECTED"
    MANUAL_VERIFICATION_SELECTED = "MANUAL_VERIFICATION_SELECTED"

    ADMIN_APPROVED = "ADMIN_APPROVED"
    ADMIN_REJECTED = "ADMIN_REJECTED"
    ADMIN_DEVICE_ACTION = "ADMIN_DEVICE_ACTION"


class VerificationMethod(str, Enum):
    SIGNED_QR = "signed_qr"
    LEGACY_QR = "legacy_qr"
    SOCKET_QR = "socket_qr"
    FACE = "face"
    MANUAL = "manual"
    WEBAUTHN = "webauthn"


class ConfidenceBucket(str, Enum):
    CONFIDENT = "confident"
    UNCERTAIN = "uncertain"
    UNKNOWN = "unknown"


class MLEndpointId(str, Enum):
    ENCODE_FACE = "encode-face"
    DETECT_FACES = "detect-faces"
    BATCH_MATCH = "batch-match"


# Enforces strict separation between security rejections and technical failures.
EVENT_CATEGORY_MAP: Dict[SecurityEventType, SecurityEventCategory] = {
    SecurityEventType.DEVICE_REGISTERED: SecurityEventCategory.LIFECYCLE,
    SecurityEventType.DEVICE_REPLACED: SecurityEventCategory.LIFECYCLE,
    SecurityEventType.DEVICE_REVOKED: SecurityEventCategory.LIFECYCLE,
    SecurityEventType.DEVICE_UNREGISTERED_ATTEMPT: (
        SecurityEventCategory.SECURITY_REJECTION
    ),
    SecurityEventType.DEVICE_UNAUTHORIZED_ATTEMPT: (
        SecurityEventCategory.SECURITY_REJECTION
    ),
    SecurityEventType.QR_INVALID_ATTEMPT: SecurityEventCategory.SECURITY_REJECTION,
    SecurityEventType.QR_EXPIRED_ATTEMPT: SecurityEventCategory.SECURITY_REJECTION,
    SecurityEventType.QR_REPLAYED_ATTEMPT: SecurityEventCategory.SECURITY_REJECTION,
    SecurityEventType.QR_UNAUTHORIZED_ATTEMPT: SecurityEventCategory.SECURITY_REJECTION,
    SecurityEventType.FACE_VERIFICATION_PASSED: (
        SecurityEventCategory.VERIFICATION_OUTCOME
    ),
    SecurityEventType.FACE_VERIFICATION_REJECTED: (
        SecurityEventCategory.SECURITY_REJECTION
    ),
    SecurityEventType.LIVENESS_VERIFICATION_PASSED: (
        SecurityEventCategory.VERIFICATION_OUTCOME
    ),
    SecurityEventType.LIVENESS_VERIFICATION_REJECTED: (
        SecurityEventCategory.SECURITY_REJECTION
    ),
    SecurityEventType.ML_SERVICE_UNAVAILABLE: SecurityEventCategory.TECHNICAL_FAILURE,
    SecurityEventType.ML_INFERENCE_FAILED: SecurityEventCategory.TECHNICAL_FAILURE,
    SecurityEventType.ML_TIMEOUT: SecurityEventCategory.TECHNICAL_FAILURE,
    SecurityEventType.ML_INVALID_INPUT: SecurityEventCategory.TECHNICAL_FAILURE,
    SecurityEventType.FALLBACK_INITIATED: (
        SecurityEventCategory.ADMINISTRATIVE_DECISION
    ),
    SecurityEventType.FALLBACK_ACCEPTED: (
        SecurityEventCategory.ADMINISTRATIVE_DECISION
    ),
    SecurityEventType.FALLBACK_REJECTED: SecurityEventCategory.SECURITY_REJECTION,
    SecurityEventType.FALLBACK_MANUAL_SELECTED: (
        SecurityEventCategory.ADMINISTRATIVE_DECISION
    ),
    SecurityEventType.ADMIN_SECURITY_APPROVED: (
        SecurityEventCategory.ADMINISTRATIVE_DECISION
    ),
    SecurityEventType.ADMIN_SECURITY_REJECTED: SecurityEventCategory.SECURITY_REJECTION,
    SecurityEventType.ADMIN_DEVICE_ACTION: (
        SecurityEventCategory.ADMINISTRATIVE_DECISION
    ),
}


def _validate_hex64(value: Optional[str], field_name: str) -> Optional[str]:
    if value is None:
        return None
    if not _HEX64_RE.fullmatch(value):
        raise ValueError(f"{field_name} must be a 64-char lowercase hex digest")
    return value


def _validate_utc_datetime(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("occurred_at must be timezone-aware")
    return value.astimezone(timezone.utc)


def _validate_ref(value: Optional[str], field_name: str) -> Optional[str]:
    if value is None:
        return None
    if not _ID_REF_RE.fullmatch(value):
        raise ValueError(f"{field_name} contains invalid characters or length")
    return value


class SecurityEventMetadata(BaseModel):
    """Strict allowlist of non-sensitive diagnostic metadata."""

    model_config = ConfigDict(extra="forbid")

    credential_id_hmac: Optional[str] = None
    previous_credential_id_hmac: Optional[str] = None
    device_id_hmac: Optional[str] = None
    nonce_hmac: Optional[str] = None
    verification_method: Optional[VerificationMethod] = None
    fallback_method: Optional[str] = None
    ml_endpoint: Optional[MLEndpointId] = None
    http_status: Optional[int] = Field(default=None, ge=100, le=599)
    timeout_ms: Optional[int] = Field(default=None, ge=1, le=300000)
    liveness_passed: Optional[bool] = None
    confidence_bucket: Optional[ConfidenceBucket] = None
    distance_bucket: Optional[Literal["within_radius", "outside_radius"]] = None
    admin_action_detail: Optional[
        Literal[
            "manual_override",
            "device_reset",
            "identity_verified",
            "policy_violation",
            "suspicious_activity",
        ]
    ] = None

    @field_validator(
        "credential_id_hmac",
        "previous_credential_id_hmac",
        "device_id_hmac",
        "nonce_hmac",
    )
    @classmethod
    def _check_hmac_hex(cls, value: Optional[str], info) -> Optional[str]:
        return _validate_hex64(value, info.field_name)

    @field_validator("fallback_method")
    @classmethod
    def _check_fallback_method(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if not _FALLBACK_METHOD_RE.fullmatch(value):
            raise ValueError("fallback_method must match ^[a-z0-9_]{1,32}$")
        return value


class SecurityEventCreate(BaseModel):
    """Validated input contract for internal security-event producers."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=SCHEMA_VERSION, ge=1, le=SCHEMA_VERSION)
    event_type: SecurityEventType
    category: SecurityEventCategory
    outcome_status: SecurityEventOutcome
    reason_code: SecurityReasonCode
    source: str
    occurred_at: Optional[datetime] = None

    actor_type: SecurityActorType
    actor_role: Optional[SecurityActorRole] = None
    actor_id: Optional[str] = None
    student_id: Optional[str] = None
    institution_id: Optional[str] = None
    subject_id: Optional[str] = None

    # Kept strictly separate: live attendance session vs. hashed auth session.
    attendance_session_id: Optional[str] = None
    auth_session_id_hmac: Optional[str] = None
    attendance_id: Optional[str] = None

    correlation_id: Optional[str] = None
    idempotency_key: Optional[str] = None
    metadata: SecurityEventMetadata = Field(default_factory=SecurityEventMetadata)

    @field_validator("occurred_at")
    @classmethod
    def _check_occurred_at(cls, value: Optional[datetime]) -> Optional[datetime]:
        return _validate_utc_datetime(value)

    @field_validator("source")
    @classmethod
    def _check_source(cls, value: str) -> str:
        if not _SOURCE_RE.fullmatch(value):
            raise ValueError("source must match ^[a-z0-9_.-]{1,64}$")
        return value

    @field_validator(
        "actor_id",
        "student_id",
        "institution_id",
        "subject_id",
        "attendance_session_id",
        "attendance_id",
    )
    @classmethod
    def _check_refs(cls, value: Optional[str], info) -> Optional[str]:
        return _validate_ref(value, info.field_name)

    @field_validator("auth_session_id_hmac")
    @classmethod
    def _check_auth_session_hmac(cls, value: Optional[str]) -> Optional[str]:
        return _validate_hex64(value, "auth_session_id_hmac")

    @field_validator("correlation_id")
    @classmethod
    def _check_correlation_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if not _CORRELATION_ID_RE.fullmatch(value):
            raise ValueError("correlation_id must match ^[A-Za-z0-9._-]{1,64}$")
        return value

    @field_validator("idempotency_key")
    @classmethod
    def _check_idempotency_key(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if not _IDEMPOTENCY_KEY_RE.fullmatch(value):
            raise ValueError("idempotency_key must match ^[A-Za-z0-9:._-]{1,256}$")
        return value

    @model_validator(mode="after")
    def _validate_cross_fields(self) -> "SecurityEventCreate":
        expected_cat = EVENT_CATEGORY_MAP[self.event_type]
        if self.category != expected_cat:
            raise ValueError(
                f"category '{self.category.value}' does not match "
                f"event_type '{self.event_type.value}' "
                f"(expected '{expected_cat.value}')"
            )
        if self.actor_type == SecurityActorType.ANONYMOUS and self.actor_id is not None:
            raise ValueError("anonymous events must not set actor_id")
        if self.actor_type == SecurityActorType.USER and self.actor_id is None:
            raise ValueError("user events require actor_id")
        return self


class SecurityEventRecord(BaseModel):
    """Normalized append-oriented record suitable for persistence."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    schema_version: int = Field(default=SCHEMA_VERSION, ge=1, le=SCHEMA_VERSION)
    event_type: SecurityEventType
    category: SecurityEventCategory
    outcome_status: SecurityEventOutcome
    reason_code: SecurityReasonCode
    source: str
    occurred_at: datetime
    recorded_at: datetime

    actor_type: SecurityActorType
    actor_role: Optional[SecurityActorRole] = None
    actor_id: Optional[str] = None
    student_id: Optional[str] = None
    institution_id: Optional[str] = None
    subject_id: Optional[str] = None
    attendance_session_id: Optional[str] = None
    auth_session_id_hmac: Optional[str] = None
    attendance_id: Optional[str] = None
    correlation_id: Optional[str] = None
    idempotency_fingerprint: Optional[str] = None
    idempotency_key_version: Optional[str] = None
    semantic_fingerprint: Optional[str] = None
    metadata: SecurityEventMetadata = Field(default_factory=SecurityEventMetadata)

    @field_validator("idempotency_fingerprint", "semantic_fingerprint")
    @classmethod
    def _check_fingerprint_hex(cls, value: Optional[str], info) -> Optional[str]:
        return _validate_hex64(value, info.field_name)

    @field_validator("occurred_at", "recorded_at")
    @classmethod
    def _check_timestamps_utc(cls, value: datetime) -> datetime:
        normalized = _validate_utc_datetime(value)
        if normalized is None:
            raise ValueError("timestamp must be a timezone-aware UTC datetime")
        return normalized

    def to_mongo_doc(self) -> dict:
        """Serialize to a MongoDB-safe dict omitting unset fields."""
        data = self.model_dump(mode="python")
        data["event_type"] = self.event_type.value
        data["category"] = self.category.value
        data["outcome_status"] = self.outcome_status.value
        data["reason_code"] = self.reason_code.value
        data["actor_type"] = self.actor_type.value
        if self.actor_role is not None:
            data["actor_role"] = self.actor_role.value
        if data.get("idempotency_fingerprint") is None:
            data.pop("idempotency_fingerprint", None)
        if data.get("idempotency_key_version") is None:
            data.pop("idempotency_key_version", None)
        if data.get("semantic_fingerprint") is None:
            data.pop("semantic_fingerprint", None)
        data["metadata"] = self.metadata.model_dump(mode="json", exclude_none=True)
        return data


def normalize_security_event(
    payload: SecurityEventCreate,
    *,
    server_correlation_id: Optional[str] = None,
    event_id: Optional[str] = None,
    recorded_at: Optional[datetime] = None,
    idempotency_fingerprint: Optional[str] = None,
    idempotency_key_version: Optional[str] = None,
    semantic_fingerprint: Optional[str] = None,
) -> SecurityEventRecord:
    """Convert a validated `SecurityEventCreate` into a normalized UTC record.

    - `recorded_at` is always the server-generated persistence timestamp (UTC).
    - `occurred_at` preserves the validated producer-supplied occurrence time;
      when omitted by the producer, it falls back explicitly to `recorded_at`.
    - Prefers `server_correlation_id` over any caller-supplied value so untrusted
      inbound headers cannot override server-generated correlation tracking.
    """
    resolved_recorded_at = recorded_at or datetime.now(timezone.utc)
    resolved_occurred_at = payload.occurred_at or resolved_recorded_at
    correlation_id = server_correlation_id or payload.correlation_id
    return SecurityEventRecord(
        event_id=event_id or str(uuid.uuid4()),
        schema_version=payload.schema_version,
        event_type=payload.event_type,
        category=payload.category,
        outcome_status=payload.outcome_status,
        reason_code=payload.reason_code,
        source=payload.source,
        occurred_at=resolved_occurred_at,
        recorded_at=resolved_recorded_at,
        actor_type=payload.actor_type,
        actor_role=payload.actor_role,
        actor_id=payload.actor_id,
        student_id=payload.student_id,
        institution_id=payload.institution_id,
        subject_id=payload.subject_id,
        attendance_session_id=payload.attendance_session_id,
        auth_session_id_hmac=payload.auth_session_id_hmac,
        attendance_id=payload.attendance_id,
        correlation_id=correlation_id,
        idempotency_fingerprint=idempotency_fingerprint,
        idempotency_key_version=idempotency_key_version,
        semantic_fingerprint=semantic_fingerprint,
        metadata=payload.metadata,
    )
