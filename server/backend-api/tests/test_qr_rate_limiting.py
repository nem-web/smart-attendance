"""Tests for QR attendance rate limiting (#522)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.limiter import limiter
from app.api.routes.auth import create_access_token
from app.main import app


@pytest.mark.asyncio
async def test_qr_attendance_rate_limiting_returns_429_with_retry_after():
    """Burst requests to /attendance/mark-qr should be throttled with 429 and Retry-After."""
    limiter.enabled = True
    limiter.reset()
    token = create_access_token(
        user_id="507f1f77bcf86cd799439011",
        role="student",
        email="student@example.com",
    )
    headers = {"Authorization": f"Bearer {token}"}
    fake_db = MagicMock()
    fake_db.users.find_one = AsyncMock(return_value=None)
    transport = ASGITransport(app=app, client=("192.168.1.100", 12345))
    with patch("app.api.routes.attendance.db", fake_db):
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # First 30 requests should not be rate-limited (RATE_LIMIT_ATTENDANCE_MARK=30/minute)
            for _ in range(30):
                response = await client.post(
                    "/api/attendance/mark-qr",
                    headers=headers,
                    json={
                        "subjectId": "507f1f77bcf86cd799439011",
                        "date": "2026-01-01",
                        "token": "test_token",
                        "sessionId": "sess-1",
                        "latitude": 28.6,
                        "longitude": 77.2,
                    },
                )
                assert response.status_code != 429

            # 31st request within the window should be rate-limited
            response = await client.post(
                "/api/attendance/mark-qr",
                headers=headers,
                json={
                    "subjectId": "507f1f77bcf86cd799439011",
                    "date": "2026-01-01",
                    "token": "test_token",
                    "sessionId": "sess-1",
                    "latitude": 28.6,
                    "longitude": 77.2,
                },
            )
            assert response.status_code == 429
            assert "Retry-After" in response.headers
