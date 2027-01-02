"""Unit and API tests for session-scoped video processing contract (#645)."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
from io import BytesIO
import logging
from unittest.mock import AsyncMock, MagicMock, patch

from bson import ObjectId
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from slowapi.errors import RateLimitExceeded
from structlog.testing import capture_logs

from app.api.routes import attendance, video_attendance as video_route
from app.core.limiter import limiter, rate_limit_exceeded_handler
from app.services import ml_client as ml_client_module
from app.services import video_attendance as video_service
from app.services.ml_client import MLTimeoutError, MLUnavailableError
from app.utils.jwt_token import create_jwt

SUBJECT_A = ObjectId()
SUBJECT_B = ObjectId()
TEACHER_OWNER = ObjectId()
TEACHER_OTHER = ObjectId()
STUDENT_1 = ObjectId()
STUDENT_2 = ObjectId()
STUDENT_3 = ObjectId()
STUDENT_4 = ObjectId()
STUDENT_5 = ObjectId()


def _auth_header(user_id: ObjectId, role: str = "teacher") -> dict[str, str]:
    return {"Authorization": f"Bearer {create_jwt(str(user_id), role)}"}


def _make_image_b64(
    fmt: str = "JPEG",
    size: tuple[int, int] = (32, 32),
    with_data_url: bool = True,
    with_exif: bool = False,
) -> str:
    img = Image.new("RGB", size, color=(120, 45, 200))
    buf = BytesIO()
    if fmt == "JPEG" and with_exif:
        exif = Image.Exif()
        exif[0x013B] = "SENSITIVE_EXIF_ARTIST_NAME"
        exif[0x010E] = "SENSITIVE_EXIF_DESCRIPTION"
        img.save(buf, format="JPEG", exif=exif)
    else:
        img.save(buf, format=fmt)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    if not with_data_url:
        return b64
    mime = "image/jpeg" if fmt == "JPEG" else "image/png"
    return f"data:{mime};base64,{b64}"


class _InMemorySessionsCollection:
    def __init__(self):
        self.docs: dict[str, dict] = {}

    async def insert_one(self, doc: dict):
        stored = dict(doc)
        self.docs[stored["session_id"]] = stored
        return MagicMock(inserted_id=stored["session_id"])

    async def find_one(self, query: dict):
        session_id = query.get("session_id")
        doc = self.docs.get(session_id)
        if not doc:
            return None
        for key, val in query.items():
            if doc.get(key) != val:
                return None
        return dict(doc)

    async def find_one_and_update(
        self, query: dict, update: dict, return_document=None
    ):
        doc = await self.find_one(query)
        if not doc:
            return None
        stored = self.docs[doc["session_id"]]
        for key, val in update.get("$set", {}).items():
            stored[key] = val
        return dict(stored)


class _Cursor:
    def __init__(self, docs: list[dict]):
        self._docs = docs

    async def to_list(self, length: int = 500):
        return list(self._docs[:length])


def _build_fake_db(
    *,
    enrolled_ids: list[ObjectId] | None = None,
    with_embeddings: bool = True,
):
    enrolled = enrolled_ids if enrolled_ids is not None else [STUDENT_1, STUDENT_2]
    subjects_map = {
        SUBJECT_A: {
            "_id": SUBJECT_A,
            "professor_ids": [TEACHER_OWNER],
            "students": [{"student_id": sid, "verified": True} for sid in enrolled],
        },
        SUBJECT_B: {
            "_id": SUBJECT_B,
            "professor_ids": [TEACHER_OWNER],
            "students": [{"student_id": STUDENT_1, "verified": True}],
        },
    }

    db = MagicMock()
    db.attendance_sessions = _InMemorySessionsCollection()

    async def _find_user(query, projection=None):
        uid = query.get("_id")
        if uid in (TEACHER_OWNER, TEACHER_OTHER):
            return {"_id": uid, "role": "teacher", "name": "Teacher"}
        return {"_id": uid, "role": "student", "name": "Student"}

    db.users.find_one = AsyncMock(side_effect=_find_user)
    db.users.find = MagicMock(
        side_effect=lambda query, projection=None: _Cursor(
            [
                {
                    "_id": sid,
                    "name": f"Student {idx + 1}",
                    "roll": f"R00{idx + 1}",
                }
                for idx, sid in enumerate(enrolled)
            ]
        )
    )
    db.teachers.find_one = AsyncMock(return_value={"name": "Prof"})
    db.subjects.find_one = AsyncMock(
        side_effect=lambda query, projection=None: subjects_map.get(query.get("_id"))
    )
    db.students.find = MagicMock(
        side_effect=lambda query, projection=None: _Cursor(
            [
                {
                    "userId": sid,
                    "verified": True,
                    "name": f"Student {idx + 1}",
                    "face_embeddings": [[0.11, 0.22, 0.33]],
                }
                for idx, sid in enumerate(enrolled)
            ]
            if with_embeddings
            else []
        )
    )

    # Attendance write collections MUST never be touched
    db.attendance = MagicMock()
    db.attendance.insert_one = AsyncMock()
    db.attendance.update_one = AsyncMock()
    db.attendance.bulk_write = AsyncMock()
    db.attendance_daily = MagicMock()
    db.attendance_daily.update_one = AsyncMock()
    db.subjects.update_one = AsyncMock()
    db.subjects.bulk_write = AsyncMock()
    return db


def _assert_no_attendance_writes(db):
    db.attendance.insert_one.assert_not_awaited()
    db.attendance.update_one.assert_not_awaited()
    db.attendance.bulk_write.assert_not_awaited()
    db.attendance_daily.update_one.assert_not_awaited()
    db.subjects.update_one.assert_not_awaited()
    db.subjects.bulk_write.assert_not_awaited()


@pytest.fixture
def video_app(monkeypatch):
    def _setup(
        *,
        enrolled_ids: list[ObjectId] | None = None,
        with_embeddings: bool = True,
        enable_limiter: bool = False,
    ):
        db = _build_fake_db(
            enrolled_ids=enrolled_ids,
            with_embeddings=with_embeddings,
        )
        app = FastAPI()
        app.state.limiter = limiter
        app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
        app.include_router(attendance.router, prefix="/api")

        ml_mock = MagicMock()
        ml_mock.detect_faces = AsyncMock(return_value={"success": True, "faces": []})
        ml_mock.batch_match = AsyncMock(return_value={"success": True, "matches": []})

        monkeypatch.setattr("app.api.deps.db", db)
        monkeypatch.setattr(video_route, "db", db)
        monkeypatch.setattr(attendance, "db", db)
        monkeypatch.setattr(ml_client_module, "ml_client", ml_mock)
        monkeypatch.setattr(limiter, "enabled", enable_limiter)
        if enable_limiter:
            limiter._storage.reset()

        client = TestClient(app)
        return client, db, ml_mock

    return _setup


def _create_session(client, subject_id=SUBJECT_A, teacher_id=TEACHER_OWNER) -> str:
    resp = client.post(
        "/api/attendance/sessions",
        headers=_auth_header(teacher_id),
        json={"subject_id": str(subject_id)},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["session_id"]


@pytest.mark.parametrize(
    "headers, expected_status",
    [
        (None, 401),
        ({"Authorization": "Bearer invalid.jwt.token"}, 401),
        (_auth_header(STUDENT_1, "student"), 403),
        (_auth_header(TEACHER_OTHER, "teacher"), 403),
    ],
    ids=["anonymous", "invalid-jwt", "student-role", "non-owner-teacher"],
)
def test_auth_and_role_isolation_on_session_and_frames(
    video_app, headers, expected_status
):
    client, db, _ = video_app()
    session_id = _create_session(client)

    create_resp = client.post(
        "/api/attendance/sessions",
        headers=headers,
        json={"subject_id": str(SUBJECT_A)},
    )
    assert create_resp.status_code == expected_status

    close_resp = client.post(
        f"/api/attendance/sessions/{session_id}/close",
        headers=headers,
    )
    assert close_resp.status_code == expected_status

    frames_resp = client.post(
        f"/api/attendance/sessions/{session_id}/video-frames",
        headers=headers,
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 1000,
            "frames": [{"image_base64": _make_image_b64()}],
        },
    )
    assert frames_resp.status_code == expected_status
    _assert_no_attendance_writes(db)


def test_create_session_missing_subject_returns_404(video_app):
    client, db, _ = video_app()
    resp = client.post(
        "/api/attendance/sessions",
        headers=_auth_header(TEACHER_OWNER),
        json={"subject_id": str(ObjectId())},
    )
    assert resp.status_code == 404
    _assert_no_attendance_writes(db)


def test_session_lifecycle_closed_expired_and_course_mismatch_rejected(video_app):
    client, db, _ = video_app()
    payload = {
        "subject_id": str(SUBJECT_A),
        "duration_ms": 1000,
        "frames": [{"image_base64": _make_image_b64("PNG")}],
    }

    # Missing session -> 404
    missing = client.post(
        "/api/attendance/sessions/vid_nonexistent/video-frames",
        headers=_auth_header(TEACHER_OWNER),
        json=payload,
    )
    assert missing.status_code == 404

    session_id = _create_session(client, subject_id=SUBJECT_A)

    # Course mismatch (session for Subject A used with Subject B) -> 409
    mismatch = client.post(
        f"/api/attendance/sessions/{session_id}/video-frames",
        headers=_auth_header(TEACHER_OWNER),
        json={**payload, "subject_id": str(SUBJECT_B)},
    )
    assert mismatch.status_code == 409

    # Close session -> 200 and subsequent video-frames -> 409
    closed = client.post(
        f"/api/attendance/sessions/{session_id}/close",
        headers=_auth_header(TEACHER_OWNER),
    )
    assert closed.status_code == 200
    assert closed.json()["status"] == "closed"
    assert closed.json()["closed_at"] is not None

    after_close = client.post(
        f"/api/attendance/sessions/{session_id}/video-frames",
        headers=_auth_header(TEACHER_OWNER),
        json=payload,
    )
    assert after_close.status_code == 409

    # Expired session -> 409
    expired_id = _create_session(client, subject_id=SUBJECT_A)
    db.attendance_sessions.docs[expired_id]["expires_at"] = datetime.now(
        timezone.utc
    ) - timedelta(minutes=1)
    expired_resp = client.post(
        f"/api/attendance/sessions/{expired_id}/video-frames",
        headers=_auth_header(TEACHER_OWNER),
        json=payload,
    )
    assert expired_resp.status_code == 409
    _assert_no_attendance_writes(db)


def test_malformed_and_oversized_media_rejected(video_app, monkeypatch):
    client, db, ml_mock = video_app()
    session_id = _create_session(client)
    headers = _auth_header(TEACHER_OWNER)
    url = f"/api/attendance/sessions/{session_id}/video-frames"

    # Invalid base64 -> 400
    r = client.post(
        url,
        headers=headers,
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 500,
            "frames": [{"image_base64": "!!!not-base64!!!"}],
        },
    )
    assert r.status_code == 400

    # Non-JPEG/PNG data URL (SVG/WebP) -> 400
    svg_b64 = base64.b64encode(b"<svg xmlns='http://www.w3.org/2000/svg'/>").decode()
    r = client.post(
        url,
        headers=headers,
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 500,
            "frames": [{"image_base64": f"data:image/svg+xml;base64,{svg_b64}"}],
        },
    )
    assert r.status_code == 400

    # WebP magic bytes without data URL -> 400
    webp_bytes = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 16
    r = client.post(
        url,
        headers=headers,
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 500,
            "frames": [{"image_base64": base64.b64encode(webp_bytes).decode()}],
        },
    )
    assert r.status_code == 400

    # Corrupt JPEG bytes -> 400
    corrupt_jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 32
    r = client.post(
        url,
        headers=headers,
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 500,
            "frames": [{"image_base64": base64.b64encode(corrupt_jpeg).decode()}],
        },
    )
    assert r.status_code == 400

    # Image below 10x10 minimum -> 400
    r = client.post(
        url,
        headers=headers,
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 500,
            "frames": [{"image_base64": _make_image_b64("PNG", size=(4, 4))}],
        },
    )
    assert r.status_code == 400

    # > 5 frames -> 422
    valid_frame = {"image_base64": _make_image_b64("JPEG")}
    r = client.post(
        url,
        headers=headers,
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 500,
            "frames": [valid_frame] * 6,
        },
    )
    assert r.status_code == 422

    # duration_ms > 15000 -> 422
    r = client.post(
        url,
        headers=headers,
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 15001,
            "frames": [valid_frame],
        },
    )
    assert r.status_code == 422

    # Extra unexpected JSON field -> 422
    r = client.post(
        url,
        headers=headers,
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 500,
            "frames": [valid_frame],
            "unexpected_override": True,
        },
    )
    assert r.status_code == 422

    # Oversized single frame -> 413 (use patched smaller limits to keep test fast)
    monkeypatch.setattr(video_service, "VIDEO_MAX_FRAME_BYTES", 64)
    r = client.post(
        url,
        headers=headers,
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 500,
            "frames": [valid_frame],
        },
    )
    assert r.status_code == 413

    # Total payload > VIDEO_MAX_TOTAL_BYTES across multiple small frames -> 413
    monkeypatch.setattr(video_service, "VIDEO_MAX_FRAME_BYTES", 2 * 1024 * 1024)
    monkeypatch.setattr(video_service, "VIDEO_MAX_TOTAL_BYTES", 200)
    r = client.post(
        url,
        headers=headers,
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 500,
            "frames": [valid_frame, valid_frame],
        },
    )
    assert r.status_code == 413

    # Oversized Content-Length header guard -> 413
    r = client.post(
        url,
        headers={**headers, "Content-Length": str(32 * 1024 * 1024)},
        content=b"{}",
    )
    assert r.status_code == 413

    ml_mock.detect_faces.assert_not_awaited()
    _assert_no_attendance_writes(db)


def test_ml_timeout_and_unavailable_return_504_and_503_with_no_write(video_app):
    client, db, ml_mock = video_app()
    session_id = _create_session(client)
    headers = _auth_header(TEACHER_OWNER)
    body = {
        "subject_id": str(SUBJECT_A),
        "duration_ms": 1000,
        "frames": [{"image_base64": _make_image_b64()}],
    }

    ml_mock.detect_faces = AsyncMock(side_effect=MLTimeoutError("timed out"))
    r_timeout = client.post(
        f"/api/attendance/sessions/{session_id}/video-frames",
        headers=headers,
        json=body,
    )
    assert r_timeout.status_code == 504
    assert r_timeout.json()["detail"]["error_class"] == "timeout"
    assert r_timeout.json()["detail"]["technical_status"] == "timeout"
    assert r_timeout.json()["detail"]["attendance_written"] is False

    ml_mock.detect_faces = AsyncMock(side_effect=MLUnavailableError("ml down"))
    r_unavail = client.post(
        f"/api/attendance/sessions/{session_id}/video-frames",
        headers=headers,
        json=body,
    )
    assert r_unavail.status_code == 503
    assert r_unavail.json()["detail"]["error_class"] == "ml_unavailable"
    assert r_unavail.json()["detail"]["technical_status"] == "ml_unavailable"
    assert r_unavail.json()["detail"]["attendance_written"] is False
    _assert_no_attendance_writes(db)


def test_partial_frame_failure_preserves_processed_results_and_never_writes(video_app):
    client, db, ml_mock = video_app(enrolled_ids=[STUDENT_1, STUDENT_2])
    session_id = _create_session(client)

    ml_mock.detect_faces = AsyncMock(
        side_effect=[
            {
                "success": True,
                "faces": [{"embedding": [0.1, 0.2], "is_live": True, "location": {}}],
            },
            {
                "success": True,
                "faces": [],
            },
            asyncio.TimeoutError("frame 3 timed out"),
        ]
    )
    ml_mock.batch_match = AsyncMock(
        return_value={
            "success": True,
            "matches": [
                {"face_index": 0, "student_id": str(STUDENT_1), "distance": 0.25}
            ],
        }
    )

    with patch("app.services.attendance_ledger.record_marks", AsyncMock()) as rec:
        resp = client.post(
            f"/api/attendance/sessions/{session_id}/video-frames",
            headers=_auth_header(TEACHER_OWNER),
            json={
                "subject_id": str(SUBJECT_A),
                "duration_ms": 3000,
                "frames": [
                    {"image_base64": _make_image_b64(), "frame_index": 0},
                    {"image_base64": _make_image_b64(), "frame_index": 1},
                    {"image_base64": _make_image_b64(), "frame_index": 2},
                ],
            },
        )
        rec.assert_not_awaited()

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["technical_status"] == "partial"
    assert data["error_class"] == "timeout"
    assert data["attendance_written"] is False
    assert data["frames_submitted"] == 3
    assert data["frames_processed"] == 2
    assert data["frames_failed"] == 1
    assert [f["status"] for f in data["frame_results"]] == ["ok", "ok", "timeout"]

    by_student = {r["student_id"]: r for r in data["student_results"]}
    assert by_student[str(STUDENT_1)]["outcome"] == "verified"
    assert by_student[str(STUDENT_2)]["outcome"] == "not_seen"
    _assert_no_attendance_writes(db)


def test_outcome_distinction_verified_low_confidence_liveness_mismatch_not_seen(
    video_app,
):
    enrolled = [STUDENT_1, STUDENT_2, STUDENT_3, STUDENT_4, STUDENT_5]
    client, db, ml_mock = video_app(enrolled_ids=enrolled)
    session_id = _create_session(client)

    ml_mock.detect_faces = AsyncMock(
        return_value={
            "success": True,
            "faces": [
                {"embedding": [0.1], "is_live": True, "location": {}},
                {"embedding": [0.2], "is_live": True, "location": {}},
                {"embedding": [0.3], "is_live": None, "location": {}},
                {"embedding": [0.4], "is_live": False, "location": {}},
                {"embedding": [0.5], "is_live": True, "location": {}},
            ],
        }
    )
    ml_mock.batch_match = AsyncMock(
        return_value={
            "success": True,
            "matches": [
                {"face_index": 0, "student_id": str(STUDENT_1), "distance": 0.32},
                {"face_index": 1, "student_id": str(STUDENT_2), "distance": 0.55},
                {"face_index": 2, "student_id": str(STUDENT_3), "distance": 0.25},
                {"face_index": 3, "student_id": str(STUDENT_4), "distance": 0.30},
                {"face_index": 4, "student_id": None, "distance": 0.81},
            ],
        }
    )

    resp = client.post(
        f"/api/attendance/sessions/{session_id}/video-frames",
        headers=_auth_header(TEACHER_OWNER),
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 1500,
            "frames": [{"image_base64": _make_image_b64()}],
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()

    assert data["technical_status"] == "ok"
    assert data["attendance_written"] is False
    assert ml_mock.batch_match.await_args.kwargs[
        "confident_threshold"
    ] == pytest.approx(0.40)

    by_student = {r["student_id"]: r for r in data["student_results"]}
    assert by_student[str(STUDENT_1)]["outcome"] == "verified"
    assert by_student[str(STUDENT_1)]["review_required"] is False
    assert by_student[str(STUDENT_1)]["liveness_passed"] is True

    assert by_student[str(STUDENT_2)]["outcome"] == "low_confidence"
    assert by_student[str(STUDENT_2)]["review_required"] is True

    assert by_student[str(STUDENT_3)]["outcome"] == "low_confidence"
    assert by_student[str(STUDENT_3)]["review_required"] is True
    assert by_student[str(STUDENT_3)]["liveness_passed"] is None

    assert by_student[str(STUDENT_4)]["outcome"] == "liveness_failed"
    assert by_student[str(STUDENT_4)]["review_required"] is True
    assert by_student[str(STUDENT_4)]["liveness_passed"] is False

    # STUDENT_5 absent from frames -> not_seen
    assert by_student[str(STUDENT_5)]["outcome"] == "not_seen"
    assert by_student[str(STUDENT_5)]["review_required"] is False
    assert by_student[str(STUDENT_5)]["frames_seen"] == 0

    assert data["summary"]["verified_count"] == 1
    assert data["summary"]["low_confidence_count"] == 2
    assert data["summary"]["liveness_failed_count"] == 1
    assert data["summary"]["not_seen_count"] == 1
    assert data["summary"]["unmatched_faces_count"] == 1
    assert data["summary"]["review_required"] is True
    _assert_no_attendance_writes(db)


def test_rate_limiting_enforced_per_teacher_with_retry_after(video_app):
    client, db, _ = video_app(enable_limiter=True)
    session_id = _create_session(client)
    headers = _auth_header(TEACHER_OWNER)
    body = {
        "subject_id": str(SUBJECT_A),
        "duration_ms": 500,
        "frames": [{"image_base64": _make_image_b64()}],
    }

    for _ in range(12):
        resp = client.post(
            f"/api/attendance/sessions/{session_id}/video-frames",
            headers=headers,
            json=body,
        )
        assert resp.status_code == 200

    limited = client.post(
        f"/api/attendance/sessions/{session_id}/video-frames",
        headers=headers,
        json=body,
    )
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers
    assert int(limited.headers["Retry-After"]) > 0
    _assert_no_attendance_writes(db)


def test_privacy_redaction_and_exif_stripping(video_app, caplog):
    client, db, ml_mock = video_app(enrolled_ids=[STUDENT_1])
    session_id = _create_session(client)

    exif_jpeg_data_url = _make_image_b64("JPEG", with_data_url=True, with_exif=True)
    raw_b64_marker = exif_jpeg_data_url.split(",", 1)[1][:32]
    secret_embedding = [0.987654321, -0.123456789]

    ml_mock.detect_faces = AsyncMock(
        return_value={
            "success": True,
            "faces": [{"embedding": secret_embedding, "is_live": True, "location": {}}],
        }
    )
    ml_mock.batch_match = AsyncMock(
        return_value={
            "success": True,
            "matches": [
                {"face_index": 0, "student_id": str(STUDENT_1), "distance": 0.21}
            ],
        }
    )

    caplog.set_level(logging.INFO)
    with capture_logs() as struct_logs:
        resp = client.post(
            f"/api/attendance/sessions/{session_id}/video-frames",
            headers=_auth_header(TEACHER_OWNER),
            json={
                "subject_id": str(SUBJECT_A),
                "duration_ms": 1000,
                "frames": [{"image_base64": exif_jpeg_data_url}],
            },
        )
        assert resp.status_code == 200

        ml_mock.detect_faces = AsyncMock(side_effect=MLUnavailableError("ml down"))
        fail_resp = client.post(
            f"/api/attendance/sessions/{session_id}/video-frames",
            headers=_auth_header(TEACHER_OWNER),
            json={
                "subject_id": str(SUBJECT_A),
                "duration_ms": 1000,
                "frames": [{"image_base64": exif_jpeg_data_url}],
            },
        )
        assert fail_resp.status_code == 503

    # Verify EXIF metadata was stripped before sending frame to ML
    forwarded_b64 = ml_mock.detect_faces.await_args_list[0].kwargs["image_base64"]
    forwarded_bytes = base64.b64decode(forwarded_b64)
    assert b"SENSITIVE_EXIF_ARTIST_NAME" not in forwarded_bytes
    assert b"SENSITIVE_EXIF_DESCRIPTION" not in forwarded_bytes
    with Image.open(BytesIO(forwarded_bytes)) as clean_img:
        assert len(clean_img.getexif()) == 0

    # Verify raw media and biometric embeddings are absent from logs, DB, and responses
    all_logs = f"{caplog.text}\n{struct_logs}"
    assert raw_b64_marker not in all_logs
    assert "0.987654321" not in all_logs
    assert "SENSITIVE_EXIF" not in all_logs
    assert raw_b64_marker not in resp.text
    assert "0.987654321" not in resp.text
    assert raw_b64_marker not in str(db.attendance_sessions.docs)
    assert "0.987654321" not in str(db.attendance_sessions.docs)
    _assert_no_attendance_writes(db)


def test_conflicting_liveness_and_high_distance_mismatch_outcomes(video_app):
    client, db, ml_mock = video_app(enrolled_ids=[STUDENT_1, STUDENT_2])
    session_id = _create_session(client)

    ml_mock.detect_faces = AsyncMock(
        side_effect=[
            {
                "success": True,
                "faces": [
                    {"embedding": [0.1], "is_live": True, "location": {}},
                    {"embedding": [0.2], "is_live": True, "location": {}},
                ],
            },
            {
                "success": True,
                "faces": [
                    {"embedding": [0.3], "is_live": False, "location": {}},
                ],
            },
        ]
    )
    ml_mock.batch_match = AsyncMock(
        side_effect=[
            {
                "success": True,
                "matches": [
                    {"face_index": 0, "student_id": str(STUDENT_1), "distance": 0.25},
                    {"face_index": 1, "student_id": str(STUDENT_2), "distance": 0.72},
                ],
            },
            {
                "success": True,
                "matches": [
                    {"face_index": 0, "student_id": str(STUDENT_1), "distance": 0.22},
                ],
            },
        ]
    )

    resp = client.post(
        f"/api/attendance/sessions/{session_id}/video-frames",
        headers=_auth_header(TEACHER_OWNER),
        json={
            "subject_id": str(SUBJECT_A),
            "duration_ms": 2000,
            "frames": [
                {"image_base64": _make_image_b64(), "frame_index": 0},
                {"image_base64": _make_image_b64(), "frame_index": 1},
            ],
        },
    )
    assert resp.status_code == 200, resp.text
    by_student = {r["student_id"]: r for r in resp.json()["student_results"]}
    assert by_student[str(STUDENT_1)]["outcome"] == "low_confidence"
    assert by_student[str(STUDENT_1)]["review_required"] is True
    assert by_student[str(STUDENT_2)]["outcome"] == "mismatch"
    assert by_student[str(STUDENT_2)]["review_required"] is True
    _assert_no_attendance_writes(db)
