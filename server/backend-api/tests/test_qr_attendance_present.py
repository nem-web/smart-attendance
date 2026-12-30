"""Tests for legacy QR attendance keeping valid attendance PRESENT (#641)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bson import ObjectId

from fastapi import Response
from app.api.routes.attendance import mark_attendance_qr
from app.schemas.attendance import QRAttendanceRequest
from app.utils.school_time import school_today


def _make_fake_db(session_doc: dict, student_doc: dict):
    db = MagicMock()
    db.users.find_one = AsyncMock(
        return_value={"_id": student_doc["userId"], "role": "student"}
    )
    db.subjects.find_one = AsyncMock(
        return_value={
            "_id": ObjectId(session_doc["subjectId"]),
            "location": session_doc["location"],
        }
    )
    db.qr_sessions.find_one = AsyncMock(return_value=session_doc)
    db.students.find_one = AsyncMock(return_value=student_doc)
    return db


@pytest.mark.asyncio
async def test_qr_attendance_remains_present_when_proxy_suspected(mock_qr_scan):
    student_oid = ObjectId()
    subject_oid = ObjectId()
    session_doc = {
        "sessionId": "sess-1",
        "subjectId": str(subject_oid),
        "expiresAt": datetime(2099, 1, 1, tzinfo=timezone.utc),
        "location": {"lat": 28.6, "lon": 77.2, "radius": 50.0},
    }
    student_doc = {"userId": student_oid, "name": "Alice", "roll": "101"}
    db = _make_fake_db(session_doc, student_doc)
    payload = QRAttendanceRequest(
        subjectId=str(subject_oid),
        date=school_today().isoformat(),
        token=mock_qr_scan(db, subject_oid, student_oid, session_doc["sessionId"]),
        sessionId="sess-1",
        latitude=28.7,
        longitude=77.3,
        webauthn_credential={"id": "cred-1"},
    )
    user = {"id": str(student_oid), "role": "student"}
    request = SimpleNamespace(headers={}, client=SimpleNamespace(host="127.0.0.1"))

    with (
        patch("app.api.routes.attendance.db", db),
        patch(
            "app.api.routes.attendance.parse_authentication_credential_json",
            return_value=SimpleNamespace(id="cred-1"),
        ),
        patch(
            "app.services.attendance_device_service.is_registry_active",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch("app.api.routes.attendance.verify_auth_response", new_callable=AsyncMock),
        patch(
            "app.services.qr_service.record_marks", new_callable=AsyncMock
        ) as mock_record,
        patch(
            "app.services.attendance_socket_service.sio.emit", new_callable=AsyncMock
        ),
    ):
        res = await mark_attendance_qr(
            payload=payload, request=request, response=Response(), current_user=user
        )

    assert res["proxy_suspected"] is True
    mock_record.assert_awaited_once()
    _, _, _, marks = mock_record.call_args.args
    assert marks == {student_oid: True}
    scan_audit = mock_record.call_args.kwargs["scan_audit"]
    assert scan_audit[student_oid]["isProxy"] is True


@pytest.mark.asyncio
async def test_qr_attendance_present_when_unflagged(mock_qr_scan):
    student_oid = ObjectId()
    subject_oid = ObjectId()
    session_doc = {
        "sessionId": "sess-2",
        "subjectId": str(subject_oid),
        "expiresAt": datetime(2099, 1, 1, tzinfo=timezone.utc),
        "location": {"lat": 28.6, "lon": 77.2, "radius": 5000.0},
    }
    student_doc = {"userId": student_oid, "name": "Bob", "roll": "102"}
    db = _make_fake_db(session_doc, student_doc)
    payload = QRAttendanceRequest(
        subjectId=str(subject_oid),
        date=school_today().isoformat(),
        token=mock_qr_scan(db, subject_oid, student_oid, session_doc["sessionId"]),
        sessionId="sess-2",
        latitude=28.6,
        longitude=77.2,
        webauthn_credential={"id": "cred-2"},
    )
    user = {"id": str(student_oid), "role": "student"}
    request = SimpleNamespace(headers={}, client=SimpleNamespace(host="127.0.0.1"))

    with (
        patch("app.api.routes.attendance.db", db),
        patch(
            "app.api.routes.attendance.parse_authentication_credential_json",
            return_value=SimpleNamespace(id="cred-2"),
        ),
        patch(
            "app.services.attendance_device_service.is_registry_active",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch("app.api.routes.attendance.verify_auth_response", new_callable=AsyncMock),
        patch(
            "app.services.qr_service.record_marks", new_callable=AsyncMock
        ) as mock_record,
        patch(
            "app.services.attendance_socket_service.sio.emit", new_callable=AsyncMock
        ),
    ):
        res = await mark_attendance_qr(
            payload=payload, request=request, response=Response(), current_user=user
        )

    assert res["proxy_suspected"] is False
    mock_record.assert_awaited_once()
    _, _, _, marks = mock_record.call_args.args
    assert marks == {student_oid: True}
    scan_audit = mock_record.call_args.kwargs["scan_audit"]
    assert scan_audit[student_oid]["isProxy"] is False
