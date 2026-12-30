"""Tests for QR-only registered device proof (#639)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bson import ObjectId
from fastapi import HTTPException, Response

from app.api.routes.attendance import mark_attendance, mark_attendance_qr
from app.api.routes.auth import login
from app.schemas.attendance import QRAttendanceRequest
from app.utils.school_time import school_today


def _make_qr_db(student_oid: ObjectId, subject_oid: ObjectId):
    db = MagicMock()
    db.users.find_one = AsyncMock(
        return_value={
            "_id": student_oid,
            "name": "Alice",
            "role": "student",
            "trusted_device_id": "legacy-uuid",
        }
    )
    db.subjects.find_one = AsyncMock(
        return_value={
            "_id": subject_oid,
            "location": {"lat": 28.6, "lon": 77.2, "radius": 50.0},
        }
    )
    db.qr_sessions.find_one = AsyncMock(
        return_value={
            "sessionId": "sess-1",
            "subjectId": str(subject_oid),
            "expiresAt": datetime(2099, 1, 1, tzinfo=timezone.utc),
            "location": {"lat": 28.6, "lon": 77.2, "radius": 50.0},
        }
    )
    db.students.find_one = AsyncMock(
        return_value={"userId": student_oid, "name": "Alice", "roll": "101"}
    )
    return db


@pytest.mark.asyncio
async def test_qr_rejects_unregistered_device_even_with_trusted_device_id():
    student_oid = ObjectId()
    subject_oid = ObjectId()
    db = _make_qr_db(student_oid, subject_oid)
    payload = QRAttendanceRequest(
        subjectId=str(subject_oid),
        date=school_today().isoformat(),
        token="tok-1",
        sessionId="sess-1",
        latitude=28.6,
        longitude=77.2,
    )
    request = SimpleNamespace(
        headers={"X-Device-ID": "legacy-uuid", "origin": "https://app.example"},
        client=SimpleNamespace(host="127.0.0.1"),
    )

    with (
        patch("app.api.routes.attendance.db", db),
        patch(
            "app.services.attendance_device_service.get_active_credential",
            new_callable=AsyncMock,
            return_value=None,
        ),
        pytest.raises(HTTPException) as exc_info,
    ):
        await mark_attendance_qr(
            payload=payload,
            request=request,
            response=Response(),
            current_user={"id": str(student_oid), "role": "student"},
        )

    assert exc_info.value.status_code == 403
    assert "Registered attendance device required" in exc_info.value.detail


@pytest.mark.asyncio
async def test_qr_rejects_revoked_or_replaced_device():
    student_oid = ObjectId()
    subject_oid = ObjectId()
    db = _make_qr_db(student_oid, subject_oid)
    payload = QRAttendanceRequest(
        subjectId=str(subject_oid),
        date=school_today().isoformat(),
        token="tok-1",
        sessionId="sess-1",
        latitude=28.6,
        longitude=77.2,
        webauthn_credential={"id": "revoked-cred"},
    )
    request = SimpleNamespace(
        headers={"origin": "https://app.example"},
        client=SimpleNamespace(host="127.0.0.1"),
    )

    with (
        patch("app.api.routes.attendance.db", db),
        patch(
            "app.api.routes.attendance.parse_authentication_credential_json",
            return_value=SimpleNamespace(id="revoked-cred"),
        ),
        patch(
            "app.services.attendance_device_service.is_registry_active",
            new_callable=AsyncMock,
            return_value=False,
        ),
        pytest.raises(HTTPException) as exc_info,
    ):
        await mark_attendance_qr(
            payload=payload,
            request=request,
            response=Response(),
            current_user={"id": str(student_oid), "role": "student"},
        )

    assert exc_info.value.status_code == 403
    assert "inactive or revoked" in exc_info.value.detail


@pytest.mark.asyncio
async def test_qr_succeeds_with_active_registered_device(mock_qr_scan):
    student_oid = ObjectId()
    subject_oid = ObjectId()
    db = _make_qr_db(student_oid, subject_oid)
    payload = QRAttendanceRequest(
        subjectId=str(subject_oid),
        date=school_today().isoformat(),
        token=mock_qr_scan(db, subject_oid, student_oid, "sess-1"),
        sessionId="sess-1",
        latitude=28.6,
        longitude=77.2,
        webauthn_credential={"id": "active-cred"},
    )
    request = SimpleNamespace(
        headers={"origin": "https://app.example"},
        client=SimpleNamespace(host="127.0.0.1"),
    )

    with (
        patch("app.api.routes.attendance.db", db),
        patch(
            "app.api.routes.attendance.parse_authentication_credential_json",
            return_value=SimpleNamespace(id="active-cred"),
        ),
        patch(
            "app.services.attendance_device_service.is_registry_active",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch(
            "app.api.routes.attendance.verify_auth_response",
            new_callable=AsyncMock,
        ) as mock_verify,
        patch("app.services.qr_service.record_marks", new_callable=AsyncMock),
    ):
        result = await mark_attendance_qr(
            payload=payload,
            request=request,
            response=Response(),
            current_user={"id": str(student_oid), "role": "student"},
        )

    mock_verify.assert_awaited_once()
    assert isinstance(result, dict) and "message" in result


@pytest.mark.asyncio
async def test_student_login_succeeds_from_other_device():
    student_oid = ObjectId()
    db = MagicMock()
    db.users.find_one = AsyncMock(
        return_value={
            "_id": student_oid,
            "email": "student@example.com",
            "password_hash": "hashed-password",
            "name": "Alice",
            "role": "student",
            "is_verified": True,
            "trusted_device_id": "phone-a",
            "last_logout_time": datetime.now(timezone.utc),
        }
    )
    db.refresh_tokens.insert_one = AsyncMock()
    db.users.update_one = AsyncMock()

    request = SimpleNamespace(
        headers={"X-Device-ID": "laptop-a"},
        client=SimpleNamespace(host="127.0.0.1"),
    )
    payload = SimpleNamespace(email="student@example.com", password="secret")

    with (
        patch("app.api.routes.auth.db", db),
        patch("app.api.routes.auth.verify_password", return_value=True),
        patch("app.api.routes.auth.create_access_token", return_value="access-tok"),
        patch("app.api.routes.auth.create_refresh_token", return_value="refresh-tok"),
    ):
        result = await login(payload=payload, request=request, response=Response())

    assert result["token"] == "access-tok"
    assert result["role"] == "student"


@pytest.mark.asyncio
async def test_face_attendance_does_not_require_qr_device_credential():
    student_oid = ObjectId()
    db = MagicMock()
    db.users.find_one = AsyncMock(
        return_value={
            "_id": student_oid,
            "name": "Alice",
            "role": "student",
            "trusted_device_id": "phone-a",
        }
    )

    request = SimpleNamespace(
        headers={"Authorization": "Bearer valid-token"},
        json=AsyncMock(return_value={}),
        client=SimpleNamespace(host="127.0.0.1"),
    )

    with (
        patch("app.api.routes.attendance.db", db),
        patch(
            "app.api.routes.attendance.decode_jwt",
            return_value={"user_id": str(student_oid), "role": "student"},
        ),
        pytest.raises(HTTPException) as exc_info,
    ):
        await mark_attendance(request=request, response=Response(), payload={})
    # Proceeds past device check to payload validation (400 Missing image/subject_id), not 400 X-Device-ID or 403 device mismatch
    assert exc_info.value.status_code == 400
    assert "image and subject_id required" in exc_info.value.detail
