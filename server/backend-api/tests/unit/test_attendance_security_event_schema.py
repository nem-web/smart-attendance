"""Unit tests for the attendance security-event schema (Issue #642 Stage 2.1)."""

from datetime import datetime, timedelta, timezone
import uuid

from pydantic import ValidationError
import pytest

from app.schemas.attendance_security_event import (
    EVENT_CATEGORY_MAP,
    SCHEMA_VERSION,
    ConfidenceBucket,
    MLEndpointId,
    SecurityActorRole,
    SecurityActorType,
    SecurityEventCategory,
    SecurityEventCreate,
    SecurityEventMetadata,
    SecurityEventOutcome,
    SecurityEventRecord,
    SecurityEventType,
    SecurityReasonCode,
    VerificationMethod,
    normalize_security_event,
)

_SYNTHETIC_HEX64 = "a" * 64
_SYNTHETIC_HEX64_B = "b" * 64


def _base_payload(**overrides):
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
        "attendance_session_id": "sess-synthetic-001",
        "auth_session_id_hmac": _SYNTHETIC_HEX64,
        "correlation_id": "corr-synthetic-001",
        "idempotency_key": "qr_service:qr.expired_attempt:corr-001",
    }
    data.update(overrides)
    return data


def test_valid_event_construction_and_normalization():
    past = datetime(2026, 12, 29, 8, 0, tzinfo=timezone.utc)
    payload = SecurityEventCreate(**_base_payload(occurred_at=past))
    record = normalize_security_event(payload, server_correlation_id="srv-corr-123")
    assert isinstance(record, SecurityEventRecord)
    assert uuid.UUID(record.event_id).version == 4
    assert record.schema_version == SCHEMA_VERSION
    assert record.occurred_at == past
    assert record.recorded_at.tzinfo == timezone.utc
    assert record.recorded_at > past
    # Server correlation ID takes precedence over caller value.
    assert record.correlation_id == "srv-corr-123"
    doc = record.to_mongo_doc()
    assert doc["event_type"] == "qr.expired_attempt"
    assert doc["attendance_session_id"] == "sess-synthetic-001"
    assert doc["auth_session_id_hmac"] == _SYNTHETIC_HEX64
    assert doc["metadata"] == {}


def test_all_supported_event_categories_and_types():
    assert set(EVENT_CATEGORY_MAP.keys()) == set(SecurityEventType)
    assert set(EVENT_CATEGORY_MAP.values()) == set(SecurityEventCategory)
    for event_type, category in EVENT_CATEGORY_MAP.items():
        ev = SecurityEventCreate(
            **_base_payload(
                event_type=event_type,
                category=category,
                outcome_status=SecurityEventOutcome.FAILED
                if category == SecurityEventCategory.TECHNICAL_FAILURE
                else SecurityEventOutcome.REJECTED,
                reason_code=SecurityReasonCode.ML_TIMEOUT
                if category == SecurityEventCategory.TECHNICAL_FAILURE
                else SecurityReasonCode.QR_EXPIRED,
                actor_type=SecurityActorType.SERVICE
                if category == SecurityEventCategory.TECHNICAL_FAILURE
                else SecurityActorType.USER,
            )
        )
        assert ev.category == category


def test_missing_required_fields_rejected():
    for field in ("event_type", "category", "outcome_status", "reason_code", "source"):
        bad = _base_payload()
        del bad[field]
        with pytest.raises(ValidationError):
            SecurityEventCreate(**bad)


def test_invalid_event_type_outcome_and_reason_rejected():
    with pytest.raises(ValidationError):
        SecurityEventCreate(**_base_payload(event_type="unknown.event"))
    with pytest.raises(ValidationError):
        SecurityEventCreate(**_base_payload(outcome_status="ignored"))
    with pytest.raises(ValidationError):
        SecurityEventCreate(**_base_payload(reason_code="FREE_FORM_REASON"))
    # Mismatched category (e.g., classifying ML outage as security_rejection) rejected.
    with pytest.raises(ValidationError):
        SecurityEventCreate(
            **_base_payload(
                event_type=SecurityEventType.ML_TIMEOUT,
                category=SecurityEventCategory.SECURITY_REJECTION,
                reason_code=SecurityReasonCode.ML_TIMEOUT,
            )
        )


def test_timezone_aware_timestamp_validation():
    # Naive datetime must be rejected.
    with pytest.raises(ValidationError):
        SecurityEventCreate(**_base_payload(occurred_at=datetime(2026, 12, 30, 10, 0)))

    # Non-UTC offset is normalized to UTC.
    ist = timezone(timedelta(hours=5, minutes=30))
    aware = datetime(2026, 12, 30, 15, 30, tzinfo=ist)
    ev = SecurityEventCreate(**_base_payload(occurred_at=aware))
    assert ev.occurred_at == datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)


def test_separate_attendance_and_auth_session_references():
    ev = SecurityEventCreate(
        **_base_payload(
            attendance_session_id="live-att-sess-9",
            auth_session_id_hmac=_SYNTHETIC_HEX64_B,
        )
    )
    assert ev.attendance_session_id == "live-att-sess-9"
    assert ev.auth_session_id_hmac == _SYNTHETIC_HEX64_B  # gitleaks:allow

    # Raw JWT / unhashed auth session token rejected in auth_session_id_hmac.
    with pytest.raises(ValidationError):
        SecurityEventCreate(
            **_base_payload(auth_session_id_hmac="raw-session-token-123")
        )


def test_optional_student_and_actor_references():
    anon = SecurityEventCreate(
        event_type=SecurityEventType.QR_INVALID_ATTEMPT,
        category=SecurityEventCategory.SECURITY_REJECTION,
        outcome_status=SecurityEventOutcome.REJECTED,
        reason_code=SecurityReasonCode.QR_INVALID_TOKEN,
        source="qr_service",
        actor_type=SecurityActorType.ANONYMOUS,
        actor_id=None,
        student_id=None,
    )
    assert anon.actor_id is None
    assert anon.student_id is None

    # Anonymous cannot carry actor_id; user requires actor_id.
    with pytest.raises(ValidationError):
        SecurityEventCreate(
            **_base_payload(actor_type=SecurityActorType.ANONYMOUS, actor_id="u1")
        )
    with pytest.raises(ValidationError):
        SecurityEventCreate(
            **_base_payload(actor_type=SecurityActorType.USER, actor_id=None)
        )


def test_valid_allowlisted_metadata():
    meta = SecurityEventMetadata(
        credential_id_hmac=_SYNTHETIC_HEX64,
        previous_credential_id_hmac=_SYNTHETIC_HEX64_B,
        verification_method=VerificationMethod.WEBAUTHN,
        ml_endpoint=MLEndpointId.DETECT_FACES,
        http_status=504,
        timeout_ms=5000,
        liveness_passed=False,
        confidence_bucket=ConfidenceBucket.UNCERTAIN,
        distance_bucket="within_radius",
        admin_action_detail="manual_override",
    )
    ev = SecurityEventCreate(**_base_payload(metadata=meta))
    doc = normalize_security_event(ev).to_mongo_doc()
    assert doc["metadata"]["credential_id_hmac"] == _SYNTHETIC_HEX64
    assert doc["metadata"]["liveness_passed"] is False
    assert doc["metadata"]["admin_action_detail"] == "manual_override"


@pytest.mark.parametrize(
    "unsafe_field",
    [
        {"qr_token": "eyJhbGciOiJIUzI1NiJ9.payload.sig"},
        {"private_key": "-----BEGIN PRIVATE KEY-----"},
        {"credential_secret": "secret-bytes"},
        {"otp": "123456"},
        {"password": "synthetic-password"},
        {"authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.a.b"},
        {"jwt": "eyJhbGciOiJIUzI1NiJ9.a.b"},
        {"raw_image": "data:image/jpeg;base64,/9j/4AAQ"},
        {"image_base64": "/9j/4AAQ"},
        {"embedding": [0.1, 0.2, 0.3]},
        {"face_embeddings": [[0.1, 0.2]]},
        {"request_body": {"secret": "x"}},
        {"exception_traceback": "Traceback (most recent call last)..."},
    ],
)
def test_rejects_unexpected_and_sensitive_metadata_and_top_level_fields(unsafe_field):
    with pytest.raises(ValidationError):
        SecurityEventMetadata(**unsafe_field)
    with pytest.raises(ValidationError):
        SecurityEventCreate(**_base_payload(**unsafe_field))


def test_free_form_action_note_is_rejected():
    with pytest.raises(ValidationError):
        SecurityEventMetadata(action_note="Manual review required")


def test_correlation_id_and_schema_version_validation():
    with pytest.raises(ValidationError):
        SecurityEventCreate(**_base_payload(correlation_id="bad header\nwith spaces"))
    with pytest.raises(ValidationError):
        SecurityEventCreate(**_base_payload(schema_version=2))
    with pytest.raises(ValidationError):
        SecurityEventCreate(**_base_payload(schema_version=0))
