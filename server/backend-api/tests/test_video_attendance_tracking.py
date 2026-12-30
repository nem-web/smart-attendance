"""Tests for session-based video-feed attendance tracking (#644)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException, Response

from app.api.routes.attendance import (
    VideoSessionProcessRequest,
    get_video_session_policy,
    process_video_session_attendance,
)
from app.services.video_attendance_service import process_session_video_frames


@pytest.mark.asyncio
async def test_video_session_policy_defaults():
    res = await get_video_session_policy(
        session_id="sess-video-1",
        current_user={"id": "u1", "role": "teacher"},
    )
    assert res["session_id"] == "sess-video-1"
    policy = res["policy"]
    assert policy["retain_raw_video_by_default"] is False
    assert policy["requires_explicit_consent_for_retention"] is True
    assert policy["failure_behaviour"] == "fail_closed_never_mark_present"
    assert policy["confidence_threshold"] == 0.75


@pytest.mark.asyncio
async def test_video_processing_rejects_raw_retention_without_consent():
    db = MagicMock()
    db.qr_sessions.find_one = AsyncMock(
        return_value={
            "sessionId": "sess-video-1",
            "expiresAt": datetime(2099, 1, 1, tzinfo=timezone.utc),
        }
    )
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))

    with (
        patch("app.api.routes.attendance.db", db),
        pytest.raises(HTTPException) as exc_info,
    ):
        await process_video_session_attendance(
            session_id="sess-video-1",
            request=request,
            response=Response(),
            payload=VideoSessionProcessRequest(
                frames=[], retain_raw_video=True, consent_granted=False
            ),
            current_user={"id": "t1", "role": "teacher"},
        )

    assert exc_info.value.status_code == 400
    assert "Explicit consent" in exc_info.value.detail


@pytest.mark.asyncio
async def test_video_processing_requires_active_session():
    db = MagicMock()
    db.qr_sessions.find_one = AsyncMock(return_value=None)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))

    with (
        patch("app.api.routes.attendance.db", db),
        pytest.raises(HTTPException) as exc_info,
    ):
        await process_video_session_attendance(
            session_id="missing-sess",
            request=request,
            response=Response(),
            payload=VideoSessionProcessRequest(frames=[]),
            current_user={"id": "t1", "role": "teacher"},
        )

    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_video_processing_ml_error_never_marks_present():
    db = MagicMock()
    db.qr_sessions.find_one = AsyncMock(
        return_value={
            "sessionId": "sess-video-1",
            "expiresAt": datetime(2099, 1, 1, tzinfo=timezone.utc),
        }
    )

    def _failing_matcher(_frame):
        raise RuntimeError("ML model timeout")

    result = await process_session_video_frames(
        db,
        session_id="sess-video-1",
        actor_id="t1",
        actor_role="teacher",
        frames=[{"student_id": "s1", "confidence": 0.99}],
        frame_matcher=_failing_matcher,
    )

    assert result["status"] == "failed"
    assert result["marked_present"] == []
    assert result["candidates"] == []
    assert len(result["errors"]) == 1


@pytest.mark.asyncio
async def test_video_processing_returns_review_candidates_on_success():
    db = MagicMock()
    db.qr_sessions.find_one = AsyncMock(
        return_value={
            "sessionId": "sess-video-1",
            "expiresAt": datetime(2099, 1, 1, tzinfo=timezone.utc),
        }
    )
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))

    with (
        patch("app.api.routes.attendance.db", db),
        patch(
            "app.services.ml_client.ml_client.match_faces",
            new_callable=AsyncMock,
            side_effect=[
                {"matches": [{"student_id": "s1", "confidence": 0.91}]},
                {"matches": [{"student_id": "s2", "confidence": 0.40}]},
            ],
        ),
    ):
        result = await process_video_session_attendance(
            session_id="sess-video-1",
            request=request,
            response=Response(),
            payload=VideoSessionProcessRequest(
                frames=[
                    {"image": "base64-frame-1"},
                    {"image": "base64-frame-2"},
                ]
            ),
            current_user={"id": "t1", "role": "teacher"},
        )

    assert result["status"] == "processed"
    assert result["raw_video_retained"] is False
    assert result["marked_present"] == []
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["student_id"] == "s1"
    assert result["candidates"][0]["review_status"] == "pending_review"
