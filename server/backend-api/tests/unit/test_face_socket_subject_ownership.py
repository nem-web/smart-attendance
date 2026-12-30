from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bson import ObjectId

from app.services import attendance_socket_service as sockets
from app.utils.jwt_token import create_jwt


def _make_subject_db(user_doc, subject_doc, student_docs=None):
    mock_db = MagicMock()
    mock_db.users.find_one = AsyncMock(return_value=user_doc)
    mock_db.subjects.find_one = AsyncMock(return_value=subject_doc)

    cursor = MagicMock()
    cursor.to_list = AsyncMock(return_value=student_docs or [])
    mock_db.students.find.return_value = cursor
    return mock_db


def _configure_ml(mock_ml_client, student_id: str | None = None):
    mock_ml_client.detect_faces = AsyncMock(
        return_value={
            "success": True,
            "faces": [
                {
                    "embedding": [0.1] * 128,
                    "location": {"top": 1, "right": 2, "bottom": 3, "left": 4},
                    "is_live": True,
                }
            ],
        }
    )
    mock_ml_client.match_faces = AsyncMock(
        return_value={
            "success": True,
            "match": (
                {
                    "student_id": student_id,
                    "distance": 0.1,
                    "confidence": 0.9,
                }
                if student_id
                else None
            ),
        }
    )


@pytest.mark.asyncio
async def test_process_frame_authorizes_primary_teacher_not_in_professor_ids(
    monkeypatch, mock_ml_client
):
    teacher_id = ObjectId()
    subject_id = ObjectId()
    student_id = ObjectId()
    emitted = []

    mock_db = _make_subject_db(
        user_doc={"_id": teacher_id, "role": "teacher", "name": "Owner"},
        subject_doc={
            "_id": subject_id,
            "teacher_id": teacher_id,
            "professor_ids": [],
            "students": [{"student_id": student_id, "verified": True}],
        },
        student_docs=[
            {
                "userId": student_id,
                "name": "Alice",
                "face_embeddings": [[0.1] * 128],
            }
        ],
    )
    _configure_ml(mock_ml_client, str(student_id))

    monkeypatch.setattr(sockets, "db", mock_db)
    monkeypatch.setattr(sockets, "_frame_last_processed", {})
    monkeypatch.setattr(
        sockets.sio,
        "emit",
        AsyncMock(side_effect=lambda ev, data, room=None: emitted.append((ev, data))),
    )

    await sockets.handle_process_frame(
        "sid-owner",
        {
            "token": create_jwt(str(teacher_id), "teacher"),
            "image": "base64frame",
            "subject_id": str(subject_id),
        },
    )

    # Verify projection includes teacher_id alongside students and professor_ids.
    mock_db.subjects.find_one.assert_awaited_once_with(
        {"_id": subject_id},
        {"students": 1, "professor_ids": 1, "teacher_id": 1},
    )
    mock_db.students.find.assert_called_once()
    mock_ml_client.match_faces.assert_awaited_once()
    assert not any(
        ev == "ml_error" and data.get("message") == "Forbidden" for ev, data in emitted
    )
    assert any(
        ev == "complete" and data.get("status") == "complete" for ev, data in emitted
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("use_str_id", [False, True])
async def test_process_frame_authorizes_listed_co_teacher(
    monkeypatch, mock_ml_client, use_str_id
):
    co_teacher_id = ObjectId()
    primary_teacher_id = ObjectId()
    subject_id = ObjectId()
    student_id = ObjectId()
    emitted = []

    listed_id = str(co_teacher_id) if use_str_id else co_teacher_id
    mock_db = _make_subject_db(
        user_doc={"_id": co_teacher_id, "role": "teacher"},
        subject_doc={
            "_id": subject_id,
            "teacher_id": primary_teacher_id,
            "professor_ids": [listed_id],
            "students": [{"student_id": student_id, "verified": True}],
        },
        student_docs=[
            {
                "userId": student_id,
                "name": "Bob",
                "face_embeddings": [[0.1] * 128],
            }
        ],
    )
    _configure_ml(mock_ml_client, str(student_id))

    monkeypatch.setattr(sockets, "db", mock_db)
    monkeypatch.setattr(sockets, "_frame_last_processed", {})
    monkeypatch.setattr(
        sockets.sio,
        "emit",
        AsyncMock(side_effect=lambda ev, data, room=None: emitted.append((ev, data))),
    )

    await sockets.handle_process_frame(
        "sid-co",
        {
            "token": create_jwt(str(co_teacher_id), "teacher"),
            "image": "base64frame",
            "subject_id": str(subject_id),
        },
    )

    mock_db.students.find.assert_called_once()
    mock_ml_client.match_faces.assert_awaited_once()
    assert not any(ev == "ml_error" for ev, _ in emitted)
    assert any(
        ev == "complete" and data.get("status") == "complete" for ev, data in emitted
    )


@pytest.mark.asyncio
async def test_process_frame_rejects_unrelated_teacher_without_matching(
    monkeypatch, mock_ml_client
):
    unrelated_teacher = ObjectId()
    primary_teacher = ObjectId()
    co_teacher = ObjectId()
    subject_id = ObjectId()
    emitted = []

    mock_db = _make_subject_db(
        user_doc={"_id": unrelated_teacher, "role": "teacher"},
        subject_doc={
            "_id": subject_id,
            "teacher_id": primary_teacher,
            "professor_ids": [co_teacher],
            "students": [{"student_id": ObjectId(), "verified": True}],
        },
    )
    _configure_ml(mock_ml_client, str(ObjectId()))

    monkeypatch.setattr(sockets, "db", mock_db)
    monkeypatch.setattr(sockets, "_frame_last_processed", {})
    monkeypatch.setattr(
        sockets.sio,
        "emit",
        AsyncMock(side_effect=lambda ev, data, room=None: emitted.append((ev, data))),
    )

    await sockets.handle_process_frame(
        "sid-unrelated",
        {
            "token": create_jwt(str(unrelated_teacher), "teacher"),
            "image": "base64frame",
            "subject_id": str(subject_id),
        },
    )

    assert emitted[-1] == ("ml_error", {"message": "Forbidden"})
    mock_db.students.find.assert_not_called()
    mock_ml_client.match_faces.assert_not_awaited()
    assert not any(ev in ("match_update", "complete") for ev, _ in emitted)


@pytest.mark.asyncio
async def test_process_frame_keeps_admin_authorized_when_not_assigned(
    monkeypatch, mock_ml_client
):
    admin_id = ObjectId()
    subject_id = ObjectId()
    student_id = ObjectId()
    emitted = []

    mock_db = _make_subject_db(
        user_doc={"_id": admin_id, "role": "admin"},
        subject_doc={
            "_id": subject_id,
            "teacher_id": ObjectId(),
            "professor_ids": [ObjectId()],
            "students": [{"student_id": student_id, "verified": True}],
        },
        student_docs=[],
    )
    _configure_ml(mock_ml_client, None)

    monkeypatch.setattr(sockets, "db", mock_db)
    monkeypatch.setattr(sockets, "_frame_last_processed", {})
    monkeypatch.setattr(
        sockets.sio,
        "emit",
        AsyncMock(side_effect=lambda ev, data, room=None: emitted.append((ev, data))),
    )

    await sockets.handle_process_frame(
        "sid-admin",
        {
            "token": create_jwt(str(admin_id), "admin"),
            "image": "base64frame",
            "subject_id": str(subject_id),
        },
    )

    mock_db.students.find.assert_called_once()
    mock_ml_client.match_faces.assert_awaited_once()
    assert not any(ev == "ml_error" for ev, _ in emitted)
    assert any(
        ev == "complete" and data.get("status") == "complete" for ev, data in emitted
    )


@pytest.mark.asyncio
async def test_process_frame_rejects_spoofed_client_owner_fields(
    monkeypatch, mock_ml_client
):
    unrelated_teacher = ObjectId()
    primary_teacher = ObjectId()
    subject_id = ObjectId()
    emitted = []

    mock_db = _make_subject_db(
        user_doc={"_id": unrelated_teacher, "role": "teacher"},
        subject_doc={
            "_id": subject_id,
            "teacher_id": primary_teacher,
            "professor_ids": [],
            "students": [],
        },
    )
    _configure_ml(mock_ml_client, None)

    monkeypatch.setattr(sockets, "db", mock_db)
    monkeypatch.setattr(sockets, "_frame_last_processed", {})
    monkeypatch.setattr(
        sockets.sio,
        "emit",
        AsyncMock(side_effect=lambda ev, data, room=None: emitted.append((ev, data))),
    )

    await sockets.handle_process_frame(
        "sid-spoof",
        {
            "token": create_jwt(str(unrelated_teacher), "teacher"),
            "image": "base64frame",
            "subject_id": str(subject_id),
            "teacher_id": str(primary_teacher),
            "professor_id": str(primary_teacher),
            "student_id": str(primary_teacher),
        },
    )

    assert emitted[-1] == ("ml_error", {"message": "Forbidden"})
    mock_db.students.find.assert_not_called()
    mock_ml_client.match_faces.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "subject_fields",
    [
        {},
        {"teacher_id": None},
        {"professor_ids": None},
        {"teacher_id": None, "professor_ids": None},
        {"teacher_id": "", "professor_ids": ["", None]},
        {"teacher_id": None, "professor_ids": "not-a-list"},
    ],
)
async def test_process_frame_rejects_missing_or_malformed_owner_fields_safely(
    monkeypatch, mock_ml_client, subject_fields
):
    teacher_id = ObjectId()
    subject_id = ObjectId()
    emitted = []

    mock_db = _make_subject_db(
        user_doc={"_id": teacher_id, "role": "teacher"},
        subject_doc={"_id": subject_id, "students": [], **subject_fields},
    )
    _configure_ml(mock_ml_client, None)

    monkeypatch.setattr(sockets, "db", mock_db)
    monkeypatch.setattr(sockets, "_frame_last_processed", {})
    monkeypatch.setattr(
        sockets.sio,
        "emit",
        AsyncMock(side_effect=lambda ev, data, room=None: emitted.append((ev, data))),
    )

    await sockets.handle_process_frame(
        "sid-malformed",
        {
            "token": create_jwt(str(teacher_id), "teacher"),
            "image": "base64frame",
            "subject_id": str(subject_id),
        },
    )

    assert emitted[-1] == ("ml_error", {"message": "Forbidden"})
    mock_db.students.find.assert_not_called()
    mock_ml_client.match_faces.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "role,subject_builder,spoof,expected_ok",
    [
        ("teacher", lambda uid: {"teacher_id": uid, "professor_ids": []}, False, True),
        (
            "teacher",
            lambda uid: {"teacher_id": ObjectId(), "professor_ids": [str(uid)]},
            False,
            True,
        ),
        (
            "teacher",
            lambda uid: {"teacher_id": ObjectId(), "professor_ids": [ObjectId()]},
            True,
            False,
        ),
        (
            "admin",
            lambda uid: {"teacher_id": ObjectId(), "professor_ids": [ObjectId()]},
            False,
            True,
        ),
        (
            "teacher",
            lambda uid: {"teacher_id": None, "professor_ids": None},
            False,
            False,
        ),
    ],
)
async def test_join_session_matches_subject_ownership_rules(
    monkeypatch, role, subject_builder, spoof, expected_ok
):
    user_id = ObjectId()
    subject_id = ObjectId()
    subject_doc = {"_id": subject_id, **subject_builder(user_id)}
    emitted = []
    entered = []

    mock_subjects = MagicMock()
    mock_subjects.find_one = AsyncMock(return_value=subject_doc)

    monkeypatch.setattr(
        sockets, "_socket_users", {"sid-j": {"user_id": str(user_id), "role": role}}
    )
    monkeypatch.setattr(sockets, "session_locations", {})
    monkeypatch.setattr(sockets, "active_sessions", {})
    monkeypatch.setattr(sockets, "_session_generations", {})
    monkeypatch.setattr(
        sockets.sio,
        "emit",
        AsyncMock(side_effect=lambda ev, data, room=None: emitted.append((ev, data))),
    )
    monkeypatch.setattr(
        sockets.sio,
        "enter_room",
        AsyncMock(side_effect=lambda sid, room: entered.append((sid, room))),
    )

    payload = {"sessionId": "sess-own-1", "subjectId": str(subject_id)}
    if spoof and subject_doc.get("teacher_id"):
        payload["teacher_id"] = str(subject_doc["teacher_id"])

    with patch.object(sockets.db, "subjects", mock_subjects):
        res = await sockets.handle_join_session("sid-j", payload)

    if expected_ok:
        assert res["ok"] is True
        assert entered == [("sid-j", "sess-own-1")]
        assert emitted[-1][0] == "session_joined"
    else:
        assert res is None
        assert entered == []
        assert emitted[-1] == ("scan_error", {"message": "Forbidden"})


def test_is_subject_teacher_rejects_empty_and_none_identities():
    assert sockets._is_subject_teacher(None, str(ObjectId())) is False
    assert sockets._is_subject_teacher({"teacher_id": None}, None) is False
    assert (
        sockets._is_subject_teacher({"teacher_id": None, "professor_ids": [None]}, None)
        is False
    )
    assert (
        sockets._is_subject_teacher(
            {"teacher_id": None, "professor_ids": [None]}, "None"
        )
        is False
    )
    assert (
        sockets._is_subject_teacher({"teacher_id": "", "professor_ids": [""]}, "")
        is False
    )
    assert (
        sockets._is_subject_teacher(
            {"teacher_id": "   ", "professor_ids": ["   "]}, "   "
        )
        is False
    )
    assert sockets._is_subject_teacher({"professor_ids": "abcdef"}, "a") is False
