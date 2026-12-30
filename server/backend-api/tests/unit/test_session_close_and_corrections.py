import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bson import ObjectId

from app.services import attendance_daily, attendance_socket_service as sock
from app.services.attendance_ledger import mark_id, record_marks
from scripts.reconcile_attendance import reconcile


@pytest.mark.asyncio
async def test_join_session_rejects_existing_session_takeover():
    session_id = "sess-takeover-1"
    orig_subject = ObjectId()
    other_subject = ObjectId()
    orig_teacher = str(ObjectId())
    other_teacher = str(ObjectId())

    sock.session_locations.clear()
    sock.active_sessions.clear()
    sock._socket_users.clear()

    sock.session_locations[session_id] = {
        "lat": 10.0,
        "lon": 20.0,
        "subjectId": str(orig_subject),
        "teacher_id": orig_teacher,
    }
    sock.active_sessions[session_id] = []
    sock._socket_users["sid-2"] = {"user_id": other_teacher, "role": "teacher"}

    mock_subjects = MagicMock()
    mock_subjects.find_one = AsyncMock(
        return_value={"_id": other_subject, "professor_ids": [other_teacher]}
    )

    with (
        patch.object(sock.db, "subjects", mock_subjects),
        patch.object(sock.sio, "enter_room", new=AsyncMock()) as enter_room,
        patch.object(sock.sio, "emit", new=AsyncMock()) as emit,
    ):
        res = await sock.handle_join_session(
            "sid-2",
            {"sessionId": session_id, "subjectId": str(other_subject)},
        )

    assert res == {"ok": False, "message": "Forbidden"}
    enter_room.assert_not_awaited()
    emit.assert_awaited_once_with("scan_error", {"message": "Forbidden"}, room="sid-2")
    assert sock.session_locations[session_id]["subjectId"] == str(orig_subject)
    assert sock.session_locations[session_id]["teacher_id"] == orig_teacher


@pytest.mark.asyncio
async def test_stop_and_save_session_blocks_new_scans_while_closing():
    session_id = "sess-closing-1"
    sock.session_locations.clear()
    sock.active_sessions.clear()
    sock._closing_sessions.clear()

    sock.session_locations[session_id] = {
        "lat": 0.0,
        "lon": 0.0,
        "subjectId": str(ObjectId()),
        "teacher_id": str(ObjectId()),
    }
    sock.active_sessions[session_id] = []
    sock._session_generations[session_id] = 1

    async def fake_save(sid):
        # Simulate scan arriving while _closing_sessions is active
        assert sid in sock._closing_sessions
        return 0

    with patch.object(sock, "_save_buffer_unlocked", side_effect=fake_save):
        res = await sock.stop_and_save_session(session_id, expected_generation=1)

    assert res["ok"] is True
    assert res["status"] == "closed"
    assert session_id not in sock._closing_sessions


@pytest.mark.asyncio
async def test_record_marks_preserve_existing_present_inside_transaction():
    subject_id = ObjectId()
    student_id = ObjectId()
    teacher_id = ObjectId()
    day = "2026-04-01"
    mid = mark_id(subject_id, student_id, day)

    existing_row = {
        "_id": mid,
        "subject_id": subject_id,
        "student_id": student_id,
        "date": day,
        "period": 0,
        "present": True,
        "marked_by": None,
    }

    async def empty_async_iter(items):
        for item in items:
            yield item

    mock_db = MagicMock()
    mock_db.subjects.find_one_and_update = AsyncMock(
        return_value={
            "_id": subject_id,
            "professor_ids": [teacher_id],
            "students": [
                {
                    "student_id": student_id,
                    "attendance": {"present": 1, "absent": 0},
                }
            ],
        }
    )
    mock_db.attendance.find.return_value = empty_async_iter([existing_row])
    mock_db.attendance_daily.find_one = AsyncMock(return_value=None)
    mock_db.attendance.bulk_write = AsyncMock()
    mock_db.attendance_events.insert_many = AsyncMock()
    mock_db.subjects.update_one = AsyncMock()

    async def run_tx(fn):
        return await fn(mock_session)

    mock_session = MagicMock()
    mock_session.with_transaction = run_tx
    mock_client = MagicMock()
    mock_client.start_session = AsyncMock(return_value=mock_session)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_db.client = mock_client

    await record_marks(
        mock_db,
        subject_id,
        day,
        {student_id: False},
        teacher=teacher_id,
        preserve_existing_present=True,
    )

    # Should not overwrite existing present=True with False
    mock_db.attendance.bulk_write.assert_not_awaited()


@pytest.mark.asyncio
async def test_attendance_daily_uses_latest_audit_event_per_student_day():
    subject_id = ObjectId()
    student_id = ObjectId()
    day = "2026-04-02"

    subject = {
        "_id": subject_id,
        "students": [{"student_id": student_id, "attendance": {}}],
    }

    async def empty_async_iter(items):
        for item in items:
            yield item

    mock_db = MagicMock()
    mock_db.attendance.find.return_value = empty_async_iter([])
    mock_db.attendance_daily.find_one = AsyncMock(return_value={})

    # Earlier proxy/absent event, followed by a later present correction event
    logs_cursor = MagicMock()
    logs_cursor.to_list = AsyncMock(
        return_value=[
            {
                "subjectId": subject_id,
                "date": day,
                "updatedAt": "2026-04-02T11:00:00Z",
                "students": [
                    {
                        "studentId": student_id,
                        "present": False,
                        "scanTime": "2026-04-02T09:00:00Z",
                    }
                ],
            },
            {
                "subjectId": subject_id,
                "date": day,
                "updatedAt": "2026-04-02T08:00:00Z",
                "students": [
                    {
                        "studentId": student_id,
                        "present": True,
                        "scanTime": "2026-04-02T10:00:00Z",
                    }
                ],
            },
        ]
    )
    mock_db.attendance_logs.find.return_value = logs_cursor

    await attendance_daily.apply_date_range(
        subject, "2026-04-01", "2026-04-03", database=mock_db
    )

    assert subject["students"][0]["attendance"] == {"present": 1, "absent": 0}


@pytest.mark.asyncio
async def test_reconcile_ignores_superseded_marked_when_canonical_exists():
    subject_id = ObjectId()
    student_id = ObjectId()
    day = "2026-04-03"
    mid = mark_id(subject_id, student_id, day)

    async def empty_async_iter(items):
        for item in items:
            yield item

    mock_db = MagicMock()
    mock_db.subjects.find_one = AsyncMock(
        return_value={
            "_id": subject_id,
            "name": "CS101",
            "students": [
                {
                    "student_id": student_id,
                    "attendance": {"present": 1, "absent": 0, "total": 1},
                }
            ],
        }
    )
    mock_db.attendance.find.return_value = empty_async_iter(
        [
            {
                "_id": mid,
                "subject_id": subject_id,
                "student_id": student_id,
                "date": day,
                "period": 0,
                "present": True,
            }
        ]
    )
    mock_db.attendance_daily.find_one = AsyncMock(
        return_value={
            "subjectId": subject_id,
            "marked": {
                day: {
                    "present": [],
                    "absent": [student_id],
                }
            },
        }
    )
    mock_db.attendance_logs.find.return_value = empty_async_iter([])

    async def run_tx(fn):
        return await fn(mock_session)

    mock_session = MagicMock()
    mock_session.with_transaction = run_tx
    mock_client = MagicMock()
    mock_client.start_session = AsyncMock(return_value=mock_session)
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_db.client = mock_client

    res = await reconcile(mock_db, subject_id, apply=False)
    assert res["conflicts"] == []


@pytest.mark.asyncio
async def test_concurrent_scans_behind_flush_deduplicate_without_duplicate_pending():
    session_id = "sess-race-1"
    subject_id = ObjectId()
    student_id = str(ObjectId())

    sock.session_locations.clear()
    sock.active_sessions.clear()
    sock._closing_sessions.clear()
    sock._socket_users.clear()

    sock.session_locations[session_id] = {
        "lat": 10.0,
        "lon": 20.0,
        "subjectId": str(subject_id),
        "teacher_id": str(ObjectId()),
    }
    sock.active_sessions[session_id] = []
    sock._socket_users["sid-a"] = {"user_id": student_id, "role": "student"}
    sock._socket_users["sid-b"] = {"user_id": student_id, "role": "student"}

    mock_subjects = MagicMock()
    mock_subjects.find_one = AsyncMock(return_value={"_id": subject_id})
    mock_students = MagicMock()
    mock_students.find_one = AsyncMock(return_value={"name": "Stu", "roll": "1"})

    payload = {
        "sessionId": session_id,
        "studentId": student_id,
        "latitude": 10.0,
        "longitude": 20.0,
        "timestamp": "2026-04-02T10:00:00Z",
    }

    with (
        patch.object(sock.db, "subjects", mock_subjects),
        patch.object(sock.db, "students", mock_students),
        patch.object(sock.sio, "emit", new=AsyncMock()) as emit,
    ):
        async with sock._acquire_session_lock(session_id):
            t1 = asyncio.create_task(sock.handle_scan_qr("sid-a", dict(payload)))
            t2 = asyncio.create_task(sock.handle_scan_qr("sid-b", dict(payload)))
            await asyncio.sleep(0.05)
        await asyncio.gather(t1, t2)

    assert len(sock.active_sessions[session_id]) == 1
    statuses = [
        call.args[1]["status"]
        for call in emit.await_args_list
        if call.args and call.args[0] == "student_scanned"
    ]
    assert sorted(statuses) == ["Duplicate", "Present"]
