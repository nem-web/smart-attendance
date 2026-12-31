"""Tests for session-bound QR validation and per-student replay protection (#637)."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.services.qr_service import validate_qr_and_mark
from app.utils.qr_token import (
    QR_JWT_ALGORITHM,
    QR_JWT_SECRET,
    create_qr_token,
    decode_qr_token,
)


def test_decode_qr_token_rejects_future_dated():
    future_s = int(time.time()) + 60
    payload = {
        "course_id": str(ObjectId()),
        "teacher_id": str(ObjectId()),
        "session_id": "sess-1",
        "generation": "gen-1",
        "timestamp": future_s * 1000,
        "nonce": "abc123",
        "iat": future_s,
        "exp": future_s + 10,
    }
    token = jwt.encode(payload, QR_JWT_SECRET, algorithm=QR_JWT_ALGORITHM)
    with pytest.raises(jwt.InvalidTokenError):
        decode_qr_token(token)


def test_decode_qr_token_rejects_tampered_and_expired():
    token = create_qr_token(str(ObjectId()), str(ObjectId()), "sess-1", "gen-1")
    tampered = token[:-4] + "XXXX"
    with pytest.raises(jwt.InvalidTokenError):
        decode_qr_token(tampered)

    expired_payload = {
        "course_id": str(ObjectId()),
        "teacher_id": str(ObjectId()),
        "session_id": "sess-1",
        "generation": "gen-1",
        "timestamp": int(time.time() - 100) * 1000,
        "nonce": "abc123",
        "iat": int(time.time() - 100),
        "exp": int(time.time() - 90),
    }
    expired_token = jwt.encode(
        expired_payload, QR_JWT_SECRET, algorithm=QR_JWT_ALGORITHM
    )
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_qr_token(expired_token)


@pytest.mark.asyncio
async def test_multi_student_shared_qr_and_per_student_replay():
    course_oid = ObjectId()
    teacher_id = str(ObjectId())
    student_a = ObjectId()
    student_b = ObjectId()
    session_id = "sess-live-1"
    generation = "gen-1"

    token = create_qr_token(str(course_oid), teacher_id, session_id, generation)
    used_nonces: set[str] = set()

    async def fake_consume_nonce(nonce_key: str) -> bool:
        if nonce_key in used_nonces:
            return False
        used_nonces.add(nonce_key)
        return True

    db = MagicMock()
    db.attendance.find_one = AsyncMock(return_value=None)
    db.qr_attendance.find_one = AsyncMock(return_value=None)
    db.qr_attendance.insert_one = AsyncMock()
    db.qr_attendance.create_index = AsyncMock()
    db.subjects.find_one = AsyncMock(
        return_value={
            "_id": course_oid,
            "teacher_id": ObjectId(teacher_id),
            "students": [{"student_id": student_a}, {"student_id": student_b}],
            "location": {"lat": 28.6, "lon": 77.2, "radius": 100.0},
        }
    )

    class _Lock:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *args):
            return False

    with (
        patch("app.services.qr_service.db", db),
        patch("app.services.qr_service.qr_attendance_col", db.qr_attendance),
        patch(
            "app.services.qr_service.consume_nonce",
            side_effect=fake_consume_nonce,
        ),
        patch("app.services.qr_service.record_marks", new_callable=AsyncMock),
        patch("app.services.qr_service.notify_scan", new_callable=AsyncMock),
        patch(
            "app.services.qr_service.sessions._acquire_session_lock",
            return_value=_Lock(),
        ),
        patch(
            "app.services.qr_service.sessions.require_qr_session",
            return_value={"lat": 28.6, "lon": 77.2},
        ),
    ):
        # Student A succeeds
        res_a = await validate_qr_and_mark(
            token, str(student_a), {"lat": 28.6, "lng": 77.2}
        )
        assert isinstance(res_a, dict)

        # Student B succeeds with the same shared QR token
        res_b = await validate_qr_and_mark(
            token, str(student_b), {"lat": 28.6, "lng": 77.2}
        )
        assert isinstance(res_b, dict)

        # Student A replaying the same QR token is rejected (409)
        with pytest.raises(HTTPException) as exc_info:
            await validate_qr_and_mark(
                token, str(student_a), {"lat": 28.6, "lng": 77.2}
            )
        assert exc_info.value.status_code == 409
        assert "already used" in exc_info.value.detail
