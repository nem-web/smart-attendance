"""Unit tests for Issue #592 hardening: QR nonce lifecycle, Socket.IO auth/batching,
ledger idempotency, alternate writer routing, canonical-first reports, and reconciliation.
"""

from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.services import attendance as legacy_attendance
from app.services import attendance_daily, attendance_ledger
from app.services import attendance_socket_service as sockets
from app.services import qr_service
from app.utils.jwt_token import create_jwt
from app.utils.qr_token import create_qr_token
from scripts.reconcile_attendance import reconcile


class AsyncIter:
    def __init__(self, items):
        self._items = iter(items)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self._items)
        except StopIteration:
            raise StopAsyncIteration


# ── 1. Signed QR correctness & nonce lifecycle ───────────────────────────────


@pytest.mark.asyncio
async def test_qr_invalid_student_id_does_not_burn_nonce(monkeypatch):
    consume = AsyncMock(return_value=True)
    monkeypatch.setattr(qr_service, "consume_nonce", consume)
    with pytest.raises(HTTPException) as exc:
        await qr_service.validate_qr_and_mark(
            create_qr_token(str(ObjectId())), "not-an-object-id"
        )
    assert exc.value.status_code == 400
    consume.assert_not_awaited()


@pytest.mark.asyncio
async def test_qr_unenrolled_student_does_not_burn_nonce(monkeypatch):
    course_id = ObjectId()
    student_id = ObjectId()
    other_student = ObjectId()
    mock_db = MagicMock()
    mock_db.attendance.find_one = AsyncMock(return_value=None)
    mock_db.subjects.find_one = AsyncMock(
        return_value={"_id": course_id, "students": [{"student_id": other_student}]}
    )
    qr_col = MagicMock()
    qr_col.find_one = AsyncMock(return_value=None)
    consume = AsyncMock(return_value=True)

    monkeypatch.setattr(qr_service, "db", mock_db)
    monkeypatch.setattr(qr_service, "qr_attendance_col", qr_col)
    monkeypatch.setattr(qr_service, "consume_nonce", consume)

    with pytest.raises(HTTPException) as exc:
        await qr_service.validate_qr_and_mark(
            create_qr_token(str(course_id)), str(student_id)
        )
    assert exc.value.status_code == 400
    consume.assert_not_awaited()


@pytest.mark.asyncio
async def test_qr_already_confirmed_in_attendance_does_not_burn_nonce(monkeypatch):
    course_id = ObjectId()
    student_id = ObjectId()
    mock_db = MagicMock()
    mock_db.attendance.find_one = AsyncMock(
        return_value={
            "_id": f"day:{course_id}:{student_id}:2026-01-05",
            "present": True,
        }
    )
    qr_col = MagicMock()
    qr_col.find_one = AsyncMock(return_value=None)
    consume = AsyncMock(return_value=True)

    monkeypatch.setattr(qr_service, "db", mock_db)
    monkeypatch.setattr(qr_service, "qr_attendance_col", qr_col)
    monkeypatch.setattr(qr_service, "consume_nonce", consume)

    with pytest.raises(HTTPException) as exc:
        await qr_service.validate_qr_and_mark(
            create_qr_token(str(course_id)), str(student_id)
        )
    assert exc.value.status_code == 409
    consume.assert_not_awaited()


@pytest.mark.asyncio
async def test_qr_replay_rejected_when_nonce_already_consumed(monkeypatch):
    course_id = ObjectId()
    student_id = ObjectId()
    mock_db = MagicMock()
    mock_db.attendance.find_one = AsyncMock(return_value=None)
    mock_db.subjects.find_one = AsyncMock(
        return_value={"_id": course_id, "students": [{"student_id": student_id}]}
    )
    qr_col = MagicMock()
    qr_col.find_one = AsyncMock(return_value=None)
    qr_col.create_index = AsyncMock()
    record_mock = AsyncMock()

    monkeypatch.setattr(qr_service, "db", mock_db)
    monkeypatch.setattr(qr_service, "qr_attendance_col", qr_col)
    monkeypatch.setattr(qr_service, "consume_nonce", AsyncMock(return_value=False))
    monkeypatch.setattr(qr_service, "record_marks", record_mock)

    with pytest.raises(HTTPException) as exc:
        await qr_service.validate_qr_and_mark(
            create_qr_token(str(course_id)), str(student_id)
        )
    assert exc.value.status_code == 409
    record_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_qr_releases_nonce_when_transaction_fails(monkeypatch):
    course_id = ObjectId()
    student_id = ObjectId()
    mock_db = MagicMock()
    mock_db.attendance.find_one = AsyncMock(return_value=None)
    mock_db.subjects.find_one = AsyncMock(
        return_value={"_id": course_id, "students": [{"student_id": student_id}]}
    )
    qr_col = MagicMock()
    qr_col.find_one = AsyncMock(return_value=None)
    qr_col.create_index = AsyncMock()
    release_mock = AsyncMock()

    monkeypatch.setattr(qr_service, "db", mock_db)
    monkeypatch.setattr(qr_service, "qr_attendance_col", qr_col)
    monkeypatch.setattr(qr_service, "consume_nonce", AsyncMock(return_value=True))
    monkeypatch.setattr(qr_service, "release_nonce", release_mock)
    monkeypatch.setattr(
        qr_service, "record_marks", AsyncMock(side_effect=RuntimeError("txn aborted"))
    )

    with pytest.raises(RuntimeError, match="txn aborted"):
        await qr_service.validate_qr_and_mark(
            create_qr_token(str(course_id)), str(student_id)
        )
    release_mock.assert_awaited_once()


# ── 2. Socket.IO authorization & batch isolation ─────────────────────────────


@pytest.mark.asyncio
async def test_socket_scan_rejects_unauthenticated_and_impersonated(monkeypatch):
    emitted = []
    monkeypatch.setattr(
        sockets.sio,
        "emit",
        AsyncMock(side_effect=lambda ev, data, room=None: emitted.append((ev, data))),
    )
    monkeypatch.setattr(sockets, "_socket_users", {})
    monkeypatch.setattr(sockets, "active_sessions", {})
    monkeypatch.setattr(
        sockets,
        "session_locations",
        {"s1": {"subjectId": str(ObjectId()), "lat": 0, "lon": 0}},
    )

    student_a = ObjectId()
    student_b = ObjectId()

    # Unauthenticated
    await sockets.handle_scan_qr(
        "sid1", {"sessionId": "s1", "studentId": str(student_a)}
    )
    assert emitted[-1][0] == "scan_error"
    assert sockets.active_sessions == {}

    # Authenticated as student_a trying to scan for student_b (even with data.token substitution)
    token_a = create_jwt(str(student_a), "student")
    token_b = create_jwt(str(student_b), "student")
    await sockets.connect("sid2", {}, auth={"token": token_a})
    await sockets.handle_scan_qr(
        "sid2", {"sessionId": "s1", "studentId": str(student_b), "token": token_b}
    )
    assert emitted[-1][0] == "scan_error"
    assert "Forbidden" in emitted[-1][1]["message"]
    assert sockets.active_sessions == {}
    await sockets.disconnect("sid2")
    assert "sid2" not in sockets._socket_users


@pytest.mark.asyncio
async def test_socket_save_buffer_isolates_bad_scan_and_retries_transient(monkeypatch):
    subject_id = ObjectId()
    valid_student = ObjectId()
    bad_student = ObjectId()

    valid_scan = {
        "subjectId": str(subject_id),
        "studentId": str(valid_student),
        "schoolDay": "2026-01-05",
        "timestamp": "2026-01-04T20:00:00+00:00",
        "isProxy": False,
        "distance": 1.0,
        "location": {"lat": 1.0, "lon": 2.0},
    }
    bad_scan = {
        "subjectId": str(subject_id),
        "studentId": str(bad_student),
        "schoolDay": "2026-01-05",
        "isProxy": False,
    }
    malformed_scan = {
        "subjectId": str(subject_id),
        "studentId": "bad-id",
        "isProxy": False,
    }

    monkeypatch.setitem(
        sockets.active_sessions, "mix", [valid_scan, bad_scan, malformed_scan]
    )

    async def fake_record_marks(db, subj, day, marks, **kwargs):
        if bad_student in marks:
            raise HTTPException(400, "Student not enrolled in this subject")

    monkeypatch.setattr(sockets, "record_marks", fake_record_marks)
    saved = await sockets._save_buffer("mix")
    assert saved == 1
    assert sockets.active_sessions["mix"] == []

    # Transient failure retains valid scan in buffer
    monkeypatch.setitem(sockets.active_sessions, "retry", [valid_scan])
    monkeypatch.setattr(
        sockets,
        "record_marks",
        AsyncMock(side_effect=RuntimeError("transient db error")),
    )
    with pytest.raises(RuntimeError, match="transient db error"):
        await sockets._save_buffer("retry")
    assert sockets.active_sessions["retry"] == [valid_scan]


# ── 3. Ledger idempotency ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ledger_identical_replay_is_noop(monkeypatch):
    subject = ObjectId()
    student = ObjectId()
    teacher = ObjectId()
    day = "2026-01-05"
    doc_id = attendance_ledger.mark_id(subject, student, day)

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def with_transaction(self, fn):
            return await fn(self)

    mock_db = MagicMock()
    mock_db.client.start_session = AsyncMock(return_value=FakeSession())
    mock_db.subjects.find_one_and_update = AsyncMock(
        return_value={
            "_id": subject,
            "professor_ids": [teacher],
            "students": [
                {
                    "student_id": student,
                    "attendance": {
                        "present": 1,
                        "absent": 0,
                        "total": 1,
                        "percentage": 100.0,
                        "lastMarkedAt": day,
                        "lastConfirmedBy": str(teacher),
                    },
                }
            ],
        }
    )
    mock_db.attendance.find.return_value = AsyncIter(
        [
            {
                "_id": doc_id,
                "subject_id": subject,
                "student_id": student,
                "date": day,
                "period": 0,
                "present": True,
                "marked_by": teacher,
            }
        ]
    )
    mock_db.attendance_daily.find_one = AsyncMock(
        return_value={"daily": {day: {"present": 1, "absent": 0, "total": 1}}}
    )
    mock_db.subjects.bulk_write = AsyncMock()
    mock_db.attendance.bulk_write = AsyncMock()
    mock_db.attendance_logs.update_one = AsyncMock()
    save_summary = AsyncMock()
    monkeypatch.setattr(attendance_ledger, "save_daily_summary", save_summary)

    await attendance_ledger.record_marks(
        mock_db, subject, day, {student: True}, teacher=teacher
    )
    mock_db.subjects.bulk_write.assert_not_awaited()
    mock_db.attendance.bulk_write.assert_not_awaited()
    mock_db.attendance_logs.update_one.assert_not_awaited()
    save_summary.assert_not_awaited()


# ── 4. Alternate write path routing ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_legacy_mark_attendance_period_zero_routes_through_ledger(monkeypatch):
    subject = ObjectId()
    student = ObjectId()
    record_mock = AsyncMock()
    fake_col = MagicMock()
    fake_col.find_one = AsyncMock(
        return_value={"_id": f"day:{subject}:{student}:2026-01-05"}
    )
    monkeypatch.setattr(legacy_attendance, "attendance_col", fake_col)
    monkeypatch.setattr(attendance_ledger, "record_marks", record_mock)

    res = await legacy_attendance.mark_attendance(
        {
            "student_id": str(student),
            "class_id": str(subject),
            "date": "2026-01-05",
            "period": 0,
            "status": "present",
        }
    )
    record_mock.assert_awaited_once()
    assert res["_id"] == f"day:{subject}:{student}:2026-01-05"


# ── 5. Canonical-first reports & historical fallback ─────────────────────────


@pytest.mark.asyncio
async def test_apply_date_range_merges_canonical_marked_logs_and_missing():
    subject_id = ObjectId()
    s1, s2 = ObjectId(), ObjectId()
    subject = {
        "_id": subject_id,
        "students": [
            {"student_id": s1, "attendance": {"present": 99, "absent": 99}},
            {"student_id": s2, "attendance": {"present": 99, "absent": 99}},
        ],
    }

    mock_db = MagicMock()
    # Day 1: canonical overrides s1 to False (even though marked says s1=True), s2 falls back to marked=True
    # Day 2: marked has contradictory s1 in both present and absent -> excluded
    # Day 3: daily exists, no canonical/marked, unexpired log has s1 present (s2 not in partial log -> unresolved)
    # Day 4: daily exists, no canonical/marked/logs -> missing_days = 1
    mock_db.attendance.find.return_value = AsyncIter(
        [{"student_id": s1, "date": "2026-01-01", "present": False}]
    )
    mock_db.attendance_daily.find_one = AsyncMock(
        return_value={
            "subjectId": subject_id,
            "daily": {
                "2026-01-01": {"present": 1, "absent": 1, "total": 2},
                "2026-01-02": {"present": 1, "absent": 1, "total": 2},
                "2026-01-03": {"present": 1, "absent": 1, "total": 2},
                "2026-01-04": {"present": 1, "absent": 1, "total": 2},
            },
            "marked": {
                "2026-01-01": {"present": [s1, s2], "absent": []},
                "2026-01-02": {"present": [s1], "absent": [s1, s2]},
            },
        }
    )
    mock_db.attendance_logs.find.return_value = MagicMock(
        to_list=AsyncMock(
            return_value=[
                {
                    "date": "2026-01-03",
                    "students": [{"studentId": s1, "isProxy": False}],
                }
            ]
        )
    )

    missing = await attendance_daily.apply_date_range(
        subject, date(2026, 1, 1), date(2026, 1, 4), database=mock_db
    )
    assert missing == 1
    # s1: Day1 False (canonical), Day2 excluded (contradictory), Day3 True (log) -> 1P, 1A
    assert subject["students"][0]["attendance"] == {"present": 1, "absent": 1}
    # s2: Day1 True (marked), Day2 False (marked), Day3 unresolved (partial log) -> 1P, 1A
    assert subject["students"][1]["attendance"] == {"present": 1, "absent": 1}


@pytest.mark.asyncio
async def test_apply_date_range_canonical_for_one_student_keeps_log_for_another():
    subject_id = ObjectId()
    s1, s2, s3 = ObjectId(), ObjectId(), ObjectId()
    subject = {
        "_id": subject_id,
        "students": [
            {"student_id": s1, "attendance": {}},
            {"student_id": s2, "attendance": {}},
            {"student_id": s3, "attendance": {}},
        ],
    }
    mock_db = MagicMock()
    # s1 has canonical mark on 2026-01-03; s2 has only attendance_logs; s3 is unscanned.
    mock_db.attendance.find.return_value = AsyncIter(
        [{"student_id": s1, "date": "2026-01-03", "present": False}]
    )
    mock_db.attendance_daily.find_one = AsyncMock(
        return_value={"subjectId": subject_id, "daily": {"2026-01-03": {}}}
    )
    mock_db.attendance_logs.find.return_value = MagicMock(
        to_list=AsyncMock(
            return_value=[
                {
                    "date": "2026-01-03",
                    "students": [
                        {"studentId": s1, "isProxy": False},
                        {"studentId": s2, "isProxy": False},
                    ],
                }
            ]
        )
    )
    missing = await attendance_daily.apply_date_range(
        subject, date(2026, 1, 3), date(2026, 1, 3), database=mock_db
    )
    assert missing == 0
    assert subject["students"][0]["attendance"] == {"present": 0, "absent": 1}
    assert subject["students"][1]["attendance"] == {"present": 1, "absent": 0}
    assert subject["students"][2]["attendance"] == {"present": 0, "absent": 0}


# ── 6. Reconciliation completeness ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_reconcile_imports_marked_preserves_periods_when_counters_match():
    subject_id = ObjectId()
    student_id = ObjectId()

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def with_transaction(self, fn):
            return await fn(self)

    mock_db = MagicMock()
    mock_db.client.start_session = AsyncMock(return_value=FakeSession())
    mock_db.subjects.find_one = AsyncMock(
        return_value={
            "_id": subject_id,
            "students": [
                {
                    "student_id": student_id,
                    "attendance": {"present": 1, "absent": 0, "total": 1},
                }
            ],
        }
    )
    # Period 1 legacy row should NOT be collapsed into period 0
    mock_db.attendance.find.return_value = AsyncIter(
        [
            {
                "_id": ObjectId(),
                "subject_id": subject_id,
                "student_id": student_id,
                "date": "2026-01-01",
                "period": 1,
                "present": True,
            }
        ]
    )
    mock_db.attendance_daily.find_one = AsyncMock(
        return_value={
            "subjectId": subject_id,
            "daily": {"2026-01-02": {"present": 1, "absent": 0, "total": 1}},
            "marked": {"2026-01-02": {"present": [student_id], "absent": []}},
        }
    )
    mock_db.attendance_logs.find.return_value = AsyncIter([])
    mock_db.qr_attendance.find.return_value = AsyncIter([])
    mock_db.subjects.update_one = AsyncMock()
    mock_db.attendance.insert_many = AsyncMock()
    mock_db.subjects.bulk_write = AsyncMock()

    dry = await reconcile(mock_db, subject_id, apply=False)
    assert dry["period_records"] == 1
    assert dry["candidate_marks"] == 1
    assert dry["sources"] == {"attendance_daily.marked": 1}
    assert dry["counter_mismatches"] == []
    assert dry["applied"] is False
    mock_db.attendance.insert_many.assert_not_awaited()

    applied = await reconcile(mock_db, subject_id, apply=True)
    assert applied["applied"] is True
    assert applied["counters_repaired"] is False
    mock_db.attendance.insert_many.assert_awaited_once()
    mock_db.subjects.bulk_write.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconcile_refuses_counter_repair_when_history_incomplete():
    subject_id = ObjectId()
    student_id = ObjectId()

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def with_transaction(self, fn):
            return await fn(self)

    mock_db = MagicMock()
    mock_db.client.start_session = AsyncMock(return_value=FakeSession())
    mock_db.subjects.find_one = AsyncMock(
        return_value={
            "_id": subject_id,
            "students": [
                {
                    "student_id": student_id,
                    "attendance": {"present": 10, "absent": 2, "total": 12},
                }
            ],
        }
    )
    mock_db.attendance.find.return_value = AsyncIter([])
    mock_db.attendance_daily.find_one = AsyncMock(return_value=None)
    mock_db.attendance_logs.find.return_value = AsyncIter([])
    mock_db.qr_attendance.find.return_value = AsyncIter([])
    mock_db.subjects.bulk_write = AsyncMock()

    res = await reconcile(mock_db, subject_id, apply=True, repair_counters=True)
    assert res["applied"] is False
    assert res["counters_repaired"] is False
    assert res["refused_counter_repairs"] == [str(student_id)]
    assert any("completeness contract" in c for c in res["conflicts"])
    mock_db.subjects.bulk_write.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconcile_refuses_counter_repair_even_when_calendar_days_exceed_total():
    """Adversarial Cases A-D: 10+ calendar days exist for other students,
    but this student has fewer detailed records than their lifetime total.
    """
    subject_id = ObjectId()
    student_partial = ObjectId()
    student_other = ObjectId()

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def with_transaction(self, fn):
            return await fn(self)

    mock_db = MagicMock()
    mock_db.client.start_session = AsyncMock(return_value=FakeSession())
    mock_db.subjects.find_one = AsyncMock(
        return_value={
            "_id": subject_id,
            "students": [
                {
                    "student_id": student_partial,
                    "attendance": {"present": 8, "absent": 2, "total": 10},
                },
                {
                    "student_id": student_other,
                    "attendance": {"present": 12, "absent": 0, "total": 12},
                },
            ],
        }
    )
    # 12 calendar days exist for student_other, but only 2 for student_partial.
    canonical_rows = [
        {
            "_id": f"day:{subject_id}:{student_other}:2026-01-{i + 1:02d}",
            "subject_id": subject_id,
            "student_id": student_other,
            "date": f"2026-01-{i + 1:02d}",
            "period": 0,
            "present": True,
        }
        for i in range(12)
    ] + [
        {
            "_id": f"day:{subject_id}:{student_partial}:2026-01-{i + 1:02d}",
            "subject_id": subject_id,
            "student_id": student_partial,
            "date": f"2026-01-{i + 1:02d}",
            "period": 0,
            "present": True,
        }
        for i in range(2)
    ]
    mock_db.attendance.find.return_value = AsyncIter(canonical_rows)
    mock_db.attendance_daily.find_one = AsyncMock(
        return_value={
            "subjectId": subject_id,
            "daily": {
                f"2026-01-{i + 1:02d}": {
                    "present": 2 if i < 2 else 1,
                    "absent": 0,
                    "total": 2 if i < 2 else 1,
                }
                for i in range(12)
            },
        }
    )
    mock_db.attendance_logs.find.return_value = AsyncIter([])
    mock_db.qr_attendance.find.return_value = AsyncIter([])
    mock_db.subjects.bulk_write = AsyncMock()

    res = await reconcile(mock_db, subject_id, apply=True, repair_counters=True)
    assert res["applied"] is False
    assert res["counters_repaired"] is False
    assert res["refused_counter_repairs"] == [str(student_partial)]
    mock_db.subjects.bulk_write.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconcile_refuses_counter_repair_when_five_records_reduce_present():
    """Adversarial: total=5 matches 5 detailed records (3P, 2A),
    but existing lifetime counter has 4P, 1A -> cannot reduce present from 4 to 3.
    """
    subject_id = ObjectId()
    student_id = ObjectId()

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def with_transaction(self, fn):
            return await fn(self)

    mock_db = MagicMock()
    mock_db.client.start_session = AsyncMock(return_value=FakeSession())
    mock_db.subjects.find_one = AsyncMock(
        return_value={
            "_id": subject_id,
            "students": [
                {
                    "student_id": student_id,
                    "attendance": {"present": 4, "absent": 1, "total": 5},
                }
            ],
        }
    )
    rows = [
        {
            "_id": f"day:{subject_id}:{student_id}:2026-01-{i + 1:02d}",
            "subject_id": subject_id,
            "student_id": student_id,
            "date": f"2026-01-{i + 1:02d}",
            "period": 0,
            "present": i < 3,
        }
        for i in range(5)
    ]
    mock_db.attendance.find.return_value = AsyncIter(rows)
    mock_db.attendance_daily.find_one = AsyncMock(
        return_value={
            "subjectId": subject_id,
            "daily": {
                f"2026-01-{i + 1:02d}": {
                    "present": int(i < 3),
                    "absent": int(i >= 3),
                    "total": 1,
                }
                for i in range(5)
            },
        }
    )
    mock_db.attendance_logs.find.return_value = AsyncIter([])
    mock_db.qr_attendance.find.return_value = AsyncIter([])
    mock_db.subjects.bulk_write = AsyncMock()

    res = await reconcile(mock_db, subject_id, apply=True, repair_counters=True)
    assert res["applied"] is False
    assert res["counters_repaired"] is False
    assert res["refused_counter_repairs"] == [str(student_id)]
    mock_db.subjects.bulk_write.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconcile_refuses_counter_repair_when_partial_history_exceeds_total():
    """Adversarial: 5 records exceed lifetime total=3, but history is partial
    (aggregate_only_days / partial log) -> must refuse repair.
    """
    subject_id = ObjectId()
    student_id = ObjectId()

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def with_transaction(self, fn):
            return await fn(self)

    mock_db = MagicMock()
    mock_db.client.start_session = AsyncMock(return_value=FakeSession())
    mock_db.subjects.find_one = AsyncMock(
        return_value={
            "_id": subject_id,
            "students": [
                {
                    "student_id": student_id,
                    "attendance": {"present": 2, "absent": 1, "total": 3},
                }
            ],
        }
    )
    rows = [
        {
            "_id": f"day:{subject_id}:{student_id}:2026-01-{i + 2:02d}",
            "subject_id": subject_id,
            "student_id": student_id,
            "date": f"2026-01-{i + 2:02d}",
            "period": 0,
            "present": i < 3,
        }
        for i in range(5)
    ]
    mock_db.attendance.find.return_value = AsyncIter(rows)
    # 2026-01-01 is an aggregate-only day without student-level records
    daily = {"2026-01-01": {"present": 1, "absent": 0, "total": 1}}
    for i in range(5):
        daily[f"2026-01-{i + 2:02d}"] = {
            "present": int(i < 3),
            "absent": int(i >= 3),
            "total": 1,
        }
    mock_db.attendance_daily.find_one = AsyncMock(
        return_value={"subjectId": subject_id, "daily": daily}
    )
    mock_db.attendance_logs.find.return_value = AsyncIter([])
    mock_db.qr_attendance.find.return_value = AsyncIter([])
    mock_db.subjects.bulk_write = AsyncMock()

    res = await reconcile(mock_db, subject_id, apply=True, repair_counters=True)
    assert res["applied"] is False
    assert res["counters_repaired"] is False
    assert res["aggregate_only_days"] == ["2026-01-01"]
    assert res["refused_counter_repairs"] == [str(student_id)]
    mock_db.subjects.bulk_write.assert_not_awaited()


@pytest.mark.asyncio
async def test_reconcile_imports_explicit_absent_and_latest_log_event():
    subject_id = ObjectId()
    s1, s2, s3 = ObjectId(), ObjectId(), ObjectId()

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def with_transaction(self, fn):
            return await fn(self)

    mock_db = MagicMock()
    mock_db.client.start_session = AsyncMock(return_value=FakeSession())
    mock_db.subjects.find_one = AsyncMock(
        return_value={
            "_id": subject_id,
            "students": [
                {
                    "student_id": s1,
                    "attendance": {"present": 0, "absent": 1, "total": 1},
                },
                {
                    "student_id": s2,
                    "attendance": {"present": 0, "absent": 1, "total": 1},
                },
                {
                    "student_id": s3,
                    "attendance": {"present": 0, "absent": 1, "total": 1},
                },
            ],
        }
    )
    # s3 already has canonical absent mark; older audit log had s3 present=True
    mock_db.attendance.find.return_value = AsyncIter(
        [
            {
                "_id": f"day:{subject_id}:{s3}:2026-01-01",
                "subject_id": subject_id,
                "student_id": s3,
                "date": "2026-01-01",
                "period": 0,
                "present": False,
            }
        ]
    )
    mock_db.attendance_daily.find_one = AsyncMock(
        return_value={
            "subjectId": subject_id,
            "daily": {"2026-01-01": {"present": 0, "absent": 3, "total": 3}},
        }
    )
    # s1: explicit present=False; s2: earlier present=True then later present=False; s3: stale present=True
    # Also test legacy record without explicit `present` uses `not isProxy`
    mock_db.attendance_logs.find.return_value = AsyncIter(
        [
            {
                "subjectId": subject_id,
                "date": "2026-01-01",
                "students": [
                    {
                        "studentId": s1,
                        "present": False,
                        "scanTime": "2026-01-01T10:00:00Z",
                    },
                    {
                        "studentId": s2,
                        "present": True,
                        "scanTime": "2026-01-01T09:00:00Z",
                    },
                    {
                        "studentId": s2,
                        "present": False,
                        "scanTime": "2026-01-01T10:05:00Z",
                    },
                    {
                        "studentId": s3,
                        "present": True,
                        "scanTime": "2026-01-01T09:00:00Z",
                    },
                ],
            }
        ]
    )
    mock_db.qr_attendance.find.return_value = AsyncIter([])
    mock_db.subjects.update_one = AsyncMock()
    mock_db.attendance.insert_many = AsyncMock()

    res = await reconcile(mock_db, subject_id, apply=True)
    assert res["conflicts"] == []
    assert res["applied"] is True
    assert res["candidate_marks"] == 2
    inserted = {
        d["student_id"]: d["present"]
        for d in mock_db.attendance.insert_many.call_args.args[0]
    }
    assert inserted == {s1: False, s2: False}


@pytest.mark.asyncio
async def test_reconcile_legacy_log_without_present_uses_is_proxy():
    subject_id = ObjectId()
    s1 = ObjectId()

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def with_transaction(self, fn):
            return await fn(self)

    mock_db = MagicMock()
    mock_db.client.start_session = AsyncMock(return_value=FakeSession())
    mock_db.subjects.find_one = AsyncMock(
        return_value={
            "_id": subject_id,
            "students": [
                {
                    "student_id": s1,
                    "attendance": {"present": 0, "absent": 1, "total": 1},
                }
            ],
        }
    )
    mock_db.attendance.find.return_value = AsyncIter([])
    mock_db.attendance_daily.find_one = AsyncMock(
        return_value={
            "subjectId": subject_id,
            "daily": {"2026-01-01": {"present": 0, "absent": 1, "total": 1}},
        }
    )
    mock_db.attendance_logs.find.return_value = AsyncIter(
        [
            {
                "subjectId": subject_id,
                "date": "2026-01-01",
                "students": [{"studentId": s1, "isProxy": True}],
            }
        ]
    )
    mock_db.qr_attendance.find.return_value = AsyncIter([])
    mock_db.subjects.update_one = AsyncMock()
    mock_db.attendance.insert_many = AsyncMock()

    res = await reconcile(mock_db, subject_id, apply=True)
    assert res["applied"] is True
    inserted = mock_db.attendance.insert_many.call_args.args[0]
    assert inserted[0]["present"] is False


@pytest.mark.asyncio
async def test_socket_409_retains_scans_isolates_batch_and_notifies_owner(monkeypatch):
    subject_id = ObjectId()
    teacher_id = ObjectId()
    s_ok = ObjectId()
    s_conflict = ObjectId()
    s_bad = ObjectId()

    scan_ok = {
        "subjectId": str(subject_id),
        "studentId": str(s_ok),
        "schoolDay": "2026-01-05",
        "isProxy": False,
    }
    scan_conflict = {
        "subjectId": str(subject_id),
        "studentId": str(s_conflict),
        "schoolDay": "2026-01-05",
        "isProxy": False,
    }
    scan_bad = {
        "subjectId": str(subject_id),
        "studentId": str(s_bad),
        "schoolDay": "2026-01-05",
        "isProxy": False,
    }

    emitted = []
    mock_db = MagicMock()
    mock_db.subjects.find_one = AsyncMock(
        return_value={"_id": subject_id, "professor_ids": [teacher_id]}
    )
    monkeypatch.setattr(sockets, "db", mock_db)
    monkeypatch.setattr(sockets, "_socket_users", {})
    monkeypatch.setattr(
        sockets.sio,
        "emit",
        AsyncMock(side_effect=lambda ev, data, room=None: emitted.append((ev, data))),
    )
    monkeypatch.setitem(
        sockets.session_locations,
        "sess409",
        {
            "subjectId": str(subject_id),
            "teacher_id": str(teacher_id),
            "lat": 0,
            "lon": 0,
        },
    )
    monkeypatch.setitem(
        sockets.active_sessions, "sess409", [scan_ok, scan_conflict, scan_bad]
    )

    reconciled = False

    async def fake_record_marks(db, subj, day, marks, **kwargs):
        if s_bad in marks:
            raise HTTPException(400, "Student not enrolled in this subject")
        if s_conflict in marks and not reconciled:
            raise HTTPException(409, "Reconcile this legacy school day before editing")

    monkeypatch.setattr(sockets, "record_marks", fake_record_marks)

    await sockets.connect(
        "t1", {}, auth={"token": create_jwt(str(teacher_id), "teacher")}
    )
    result = await sockets.handle_end_session("t1", {"sessionId": "sess409"})
    assert result["message"] == "Session not saved"
    assert result["status_code"] == 409
    assert result["pending"] == 1
    assert sockets.active_sessions["sess409"] == [scan_conflict]
    assert "sess409" in sockets.session_locations
    assert any(ev == "session_save_error" for ev, _ in emitted)
    assert any(ev == "scan_error" for ev, _ in emitted)

    # After reconciliation is resolved, retry succeeds and closes session
    reconciled = True
    retry_result = await sockets.stop_and_save_session("sess409")
    assert retry_result["message"] == "Session closed"
    assert "sess409" not in sockets.active_sessions
    assert "sess409" not in sockets.session_locations


@pytest.mark.asyncio
async def test_socket_session_control_requires_teacher_or_admin_and_subject_access(
    monkeypatch,
):
    emitted = []
    entered = []
    stopped = []
    subject_id = ObjectId()
    owner_teacher = ObjectId()
    other_teacher = ObjectId()
    student_id = ObjectId()
    admin_id = ObjectId()

    mock_db = MagicMock()
    mock_db.subjects.find_one = AsyncMock(
        return_value={"_id": subject_id, "professor_ids": [owner_teacher]}
    )
    monkeypatch.setattr(sockets, "db", mock_db)
    monkeypatch.setattr(sockets, "_socket_users", {})
    monkeypatch.setattr(sockets, "session_locations", {})
    monkeypatch.setattr(sockets, "active_sessions", {})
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
    monkeypatch.setattr(
        sockets,
        "stop_and_save_session",
        AsyncMock(side_effect=lambda s: stopped.append(s) or {"message": "ok"}),
    )

    # 1. Anonymous join/end rejected
    await sockets.handle_join_session(
        "anon", {"sessionId": "s1", "subjectId": str(subject_id)}
    )
    await sockets.handle_end_session("anon", {"sessionId": "s1"})
    assert len(emitted) == 2 and all(ev == "scan_error" for ev, _ in emitted)
    assert entered == [] and sockets.session_locations == {}

    # 2. Student join rejected
    await sockets.connect(
        "stud", {}, auth={"token": create_jwt(str(student_id), "student")}
    )
    await sockets.handle_join_session(
        "stud", {"sessionId": "s1", "subjectId": str(subject_id)}
    )
    assert emitted[-1][1]["message"] == "Forbidden"
    assert entered == []

    # 3. Unrelated teacher rejected
    await sockets.connect(
        "other", {}, auth={"token": create_jwt(str(other_teacher), "teacher")}
    )
    await sockets.handle_join_session(
        "other", {"sessionId": "s1", "subjectId": str(subject_id)}
    )
    assert emitted[-1][1]["message"] == "Forbidden"
    assert entered == []

    # 4. Authorized owner teacher joins & ends
    await sockets.connect(
        "owner", {}, auth={"token": create_jwt(str(owner_teacher), "teacher")}
    )
    await sockets.handle_join_session(
        "owner", {"sessionId": "s1", "subjectId": str(subject_id)}
    )
    assert entered == [("owner", "s1")]
    assert sockets.session_locations["s1"]["subjectId"] == str(subject_id)

    # Unrelated teacher cannot end owner's session
    await sockets.handle_end_session("other", {"sessionId": "s1"})
    assert stopped == []

    # Owner or admin can end session
    await sockets.connect("adm", {}, auth={"token": create_jwt(str(admin_id), "admin")})
    await sockets.handle_end_session("adm", {"sessionId": "s1"})
    assert stopped == ["s1"]


@pytest.mark.asyncio
async def test_socketio_async_server_delivers_end_session_ack_dict(monkeypatch):
    """Real python-socketio AsyncServer delivers dict return values as ACK args."""
    import socketio as sio_pkg
    from app.services import attendance_socket_service as sockets

    assert isinstance(sockets.sio, sio_pkg.AsyncServer)
    sockets._socket_users["t_ack"] = {"user_id": "admin1", "role": "admin"}
    sockets.session_locations["s_ack"] = {
        "lat": 0.0,
        "lon": 0.0,
        "subjectId": str(ObjectId()),
        "teacher_id": "admin1",
    }
    sockets.active_sessions["s_ack"] = []

    async def fake_record_marks(*args, **kwargs):
        return None

    monkeypatch.setattr(sockets, "record_marks", fake_record_marks)

    ack = await sockets.sio._trigger_event(
        "end_session", "/", "t_ack", {"sessionId": "s_ack"}
    )
    assert isinstance(ack, dict)
    assert ack["ok"] is True
    assert ack["status"] == "closed"
    assert ack["pending"] == 0


@pytest.mark.asyncio
async def test_stop_and_save_session_serializes_concurrent_calls(monkeypatch):
    """Concurrent stop_and_save_session calls on the same session never overlap."""
    import asyncio
    from app.services import attendance_socket_service as sockets

    sid = "sess_concurrent"
    sockets.active_sessions[sid] = [{"studentId": str(ObjectId()), "isProxy": False}]
    sockets.session_locations[sid] = {
        "lat": 0.0,
        "lon": 0.0,
        "subjectId": str(ObjectId()),
    }

    active_calls = 0
    max_concurrent = 0
    call_count = 0

    async def slow_save_unlocked(session_id):
        nonlocal active_calls, max_concurrent, call_count
        active_calls += 1
        max_concurrent = max(max_concurrent, active_calls)
        call_count += 1
        await asyncio.sleep(0.05)
        sockets.active_sessions.get(session_id, []).clear()
        active_calls -= 1
        return 1 if call_count == 1 else 0

    monkeypatch.setattr(sockets, "_save_buffer_unlocked", slow_save_unlocked)

    res1, res2 = await asyncio.gather(
        sockets.stop_and_save_session(sid),
        sockets.stop_and_save_session(sid),
    )
    assert max_concurrent == 1
    assert res1["ok"] is True and res2["ok"] is True


@pytest.mark.asyncio
async def test_handle_scan_qr_emits_nested_student_payload(monkeypatch):
    """handle_scan_qr emits student_scanned with nested student.{id,name,roll}."""
    from app.services import attendance_socket_service as sockets

    student_oid = ObjectId()
    subject_oid = ObjectId()
    sockets.active_sessions.clear()
    sockets.session_locations["s_qr"] = {
        "lat": 10.0,
        "lon": 20.0,
        "subjectId": str(subject_oid),
    }
    sockets._socket_users["stud_sid"] = {"user_id": str(student_oid), "role": "student"}

    class FakeSubjects:
        async def find_one(self, query, *args, **kwargs):
            return {"_id": subject_oid}

    class FakeStudents:
        async def find_one(self, query, *args, **kwargs):
            return {"userId": student_oid, "name": "Alice", "roll": "CS101"}

    class FakeDB:
        subjects = FakeSubjects()
        students = FakeStudents()

    emitted = []

    async def fake_emit(event, data, room=None):
        emitted.append((event, data, room))

    monkeypatch.setattr(sockets, "db", FakeDB())
    monkeypatch.setattr(sockets.sio, "emit", fake_emit)

    await sockets.handle_scan_qr(
        "stud_sid",
        {
            "sessionId": "s_qr",
            "studentId": str(student_oid),
            "latitude": 10.0,
            "longitude": 20.0,
        },
    )

    scanned_events = [d for ev, d, _ in emitted if ev == "student_scanned"]
    assert len(scanned_events) == 1
    payload = scanned_events[0]
    assert payload["student"] == {
        "id": str(student_oid),
        "name": "Alice",
        "roll": "CS101",
    }
    assert payload["is_proxy_suspected"] is False


@pytest.mark.asyncio
async def test_confirm_attendance_preserve_existing_present(monkeypatch):
    """preserve_existing_present=True prevents overwriting persisted present=True with absent."""
    from datetime import date
    from app.api.routes import attendance as att_routes
    from app.schemas.attendance import AttendanceConfirm

    subject_oid = ObjectId()
    present_in_db = ObjectId()
    truly_absent = ObjectId()
    teacher_id = str(ObjectId())

    class FakeCursor:
        def __init__(self, docs):
            self._docs = docs

        async def to_list(self, length=None):
            return self._docs

    class FakeSubjects:
        async def find_one(self, query, *args, **kwargs):
            return {
                "_id": subject_oid,
                "professor_ids": [teacher_id],
                "students": [
                    {"student_id": present_in_db},
                    {"student_id": truly_absent},
                ],
            }

    class FakeAttendance:
        def find(self, query, *args, **kwargs):
            assert query["subject_id"] == subject_oid
            assert "student_id" in query
            return FakeCursor([{"student_id": present_in_db}])

    class FakeDB:
        subjects = FakeSubjects()
        attendance = FakeAttendance()

    recorded = {}

    async def fake_record_marks(db_arg, subj, day, marks, **kwargs):
        recorded["marks"] = marks

    monkeypatch.setattr(att_routes, "db", FakeDB())
    monkeypatch.setattr(att_routes, "record_marks", fake_record_marks)

    payload = AttendanceConfirm(
        subject_id=str(subject_oid),
        date=date(2026, 12, 28),
        present_students=[],
        absent_students=[str(present_in_db), str(truly_absent)],
        preserve_existing_present=True,
    )
    res = await att_routes.confirm_attendance(
        payload, current_teacher={"id": teacher_id}
    )
    assert res["ok"] is True
    assert recorded["marks"] == {truly_absent: False}


@pytest.mark.asyncio
async def test_session_lock_waiter_third_op_and_cleanup(monkeypatch):
    """Waiters keep the same lock alive; 3rd ops serialize; cleanup runs at refcount 0."""
    import asyncio
    from app.services import attendance_socket_service as sockets

    sid = "sess_lock_lifecycle"
    sockets.active_sessions[sid] = [{"studentId": str(ObjectId()), "isProxy": False}]
    sockets.session_locations[sid] = {
        "lat": 0.0,
        "lon": 0.0,
        "subjectId": str(ObjectId()),
    }
    sockets._session_save_locks.pop(sid, None)
    sockets._session_lock_refs.pop(sid, None)

    task_a_entered = asyncio.Event()
    release_task_a = asyncio.Event()
    task_b_entered = asyncio.Event()
    release_task_b = asyncio.Event()

    active_calls = 0
    max_concurrent = 0
    call_num = 0
    seen_lock_ids = []

    async def gated_save(session_id):
        nonlocal active_calls, max_concurrent, call_num
        active_calls += 1
        max_concurrent = max(max_concurrent, active_calls)
        call_num += 1
        my_call = call_num
        seen_lock_ids.append(id(sockets._session_save_locks[session_id]))
        if my_call == 1:
            task_a_entered.set()
            await release_task_a.wait()
            sockets.active_sessions.get(session_id, []).clear()
        elif my_call == 2:
            task_b_entered.set()
            await release_task_b.wait()
        active_calls -= 1
        return 1 if my_call == 1 else 0

    monkeypatch.setattr(sockets, "_save_buffer_unlocked", gated_save)

    task_a = asyncio.create_task(sockets.stop_and_save_session(sid))
    await task_a_entered.wait()

    # Task B registers its reference and waits on the same lock before Task A exits.
    task_b = asyncio.create_task(sockets.stop_and_save_session(sid))
    await asyncio.sleep(0)
    assert sockets._session_lock_refs[sid] == 2
    lock_before = sockets._session_save_locks[sid]

    release_task_a.set()
    res_a = await task_a
    assert res_a["ok"] is True

    # Task B is now inside the critical section; lock entry must still be present!
    await task_b_entered.wait()
    assert sockets._session_save_locks.get(sid) is lock_before
    assert sockets._session_lock_refs[sid] == 1

    # Task C starts while Task B is still holding the lock.
    task_c = asyncio.create_task(sockets._save_buffer(sid))
    await asyncio.sleep(0)
    assert sockets._session_lock_refs[sid] == 2
    assert sockets._session_save_locks.get(sid) is lock_before

    release_task_b.set()
    res_b = await task_b
    res_c = await task_c
    assert res_b["ok"] is True
    assert res_c == 0

    assert max_concurrent == 1
    assert len(set(seen_lock_ids)) == 1
    assert sid not in sockets._session_save_locks
    assert sid not in sockets._session_lock_refs


@pytest.mark.asyncio
async def test_queued_old_stop_cannot_close_reused_session_id(monkeypatch):
    """An old queued stop_and_save_session cannot flush or close a reused session ID."""
    import asyncio
    from app.services import attendance_socket_service as sockets

    sid = "sess_reused"
    subject_oid = ObjectId()
    teacher_id = str(ObjectId())
    sockets._session_save_locks.pop(sid, None)
    sockets._session_lock_refs.pop(sid, None)
    sockets._session_generations.pop(sid, None)

    class FakeSubjects:
        async def find_one(self, query, *args, **kwargs):
            return {"_id": subject_oid, "professor_ids": [teacher_id]}

    class FakeDB:
        subjects = FakeSubjects()

    monkeypatch.setattr(sockets, "db", FakeDB())
    monkeypatch.setattr(sockets.sio, "enter_room", lambda *a, **kw: asyncio.sleep(0))
    monkeypatch.setattr(sockets.sio, "emit", lambda *a, **kw: asyncio.sleep(0))

    sockets._socket_users["t1"] = {"user_id": teacher_id, "role": "teacher"}
    await sockets.handle_join_session(
        "t1", {"sessionId": sid, "subjectId": str(subject_oid)}
    )
    sockets.active_sessions[sid] = [{"studentId": str(ObjectId()), "isProxy": False}]

    task_a_entered = asyncio.Event()
    release_task_a = asyncio.Event()
    flushed_calls = []

    async def gated_save(session_id):
        flushed_calls.append(list(sockets.active_sessions.get(session_id, [])))
        if len(flushed_calls) == 1:
            task_a_entered.set()
            await release_task_a.wait()
            sockets.active_sessions.get(session_id, []).clear()
            return 1
        return 0

    monkeypatch.setattr(sockets, "_save_buffer_unlocked", gated_save)

    # Start Task A under generation 1, capture generation 1 for an older stop request.
    old_generation = sockets._session_generations[sid]
    task_a = asyncio.create_task(sockets.stop_and_save_session(sid))
    await task_a_entered.wait()

    # Task A finishes and pops active_sessions[sid] / session_locations[sid].
    release_task_a.set()
    await task_a

    # Re-join with the same session ID (generation 2) and add a new scan.
    new_scan = {"studentId": str(ObjectId()), "isProxy": False}
    await sockets.handle_join_session(
        "t1", {"sessionId": sid, "subjectId": str(subject_oid)}
    )
    sockets.active_sessions[sid].append(new_scan)

    # Older stop request captured under generation 1 now executes.
    res_b = await sockets.stop_and_save_session(sid, expected_generation=old_generation)
    assert res_b["ok"] is False
    assert res_b["status"] == "superseded"
    # Newer session's buffer and location must remain completely intact!
    assert sockets.active_sessions[sid] == [new_scan]
    assert sid in sockets.session_locations
    assert len(flushed_calls) == 1
    assert sid not in sockets._session_lock_refs


@pytest.mark.asyncio
async def test_lock_refs_cleaned_up_on_409_and_retry_succeeds(monkeypatch):
    """HTTP 409 preserves pending scans and cleans lock refs so retry succeeds."""
    from fastapi import HTTPException
    from app.services import attendance_socket_service as sockets

    sid = "sess_409_lock"
    scan = {"studentId": str(ObjectId()), "isProxy": False}
    sockets.active_sessions[sid] = [scan]
    sockets.session_locations[sid] = {
        "lat": 0.0,
        "lon": 0.0,
        "subjectId": str(ObjectId()),
    }
    sockets._session_save_locks.pop(sid, None)
    sockets._session_lock_refs.pop(sid, None)

    attempt = 0

    async def flaky_save(session_id):
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            raise HTTPException(status_code=409, detail="Unreconciled legacy mark")
        sockets.active_sessions.get(session_id, []).clear()
        return 1

    monkeypatch.setattr(sockets, "_save_buffer_unlocked", flaky_save)

    res1 = await sockets.stop_and_save_session(sid)
    assert res1["ok"] is False
    assert res1["status"] == "reconciliation_pending"
    assert sockets.active_sessions[sid] == [scan]
    assert sid not in sockets._session_lock_refs

    res2 = await sockets.stop_and_save_session(sid)
    assert res2["ok"] is True
    assert sid not in sockets.active_sessions
    assert sid not in sockets._session_lock_refs
    assert sid not in sockets._session_save_locks
    assert sid not in sockets._session_generations


@pytest.mark.asyncio
async def test_generation_cleanup_and_monotonic_reuse(monkeypatch):
    """Closing a session cleans generation/lock/refs; reusing ID gets strictly higher gen."""
    import asyncio
    from app.services import attendance_socket_service as sockets

    sid = "sess_mono_reuse"
    subject_oid = ObjectId()
    teacher_id = str(ObjectId())

    class FakeSubjects:
        async def find_one(self, query, *args, **kwargs):
            return {"_id": subject_oid, "professor_ids": [teacher_id]}

    class FakeDB:
        subjects = FakeSubjects()

    monkeypatch.setattr(sockets, "db", FakeDB())
    monkeypatch.setattr(sockets.sio, "enter_room", lambda *a, **kw: asyncio.sleep(0))
    monkeypatch.setattr(sockets.sio, "emit", lambda *a, **kw: asyncio.sleep(0))
    sockets._socket_users["t_mono"] = {"user_id": teacher_id, "role": "teacher"}

    await sockets.handle_join_session(
        "t_mono", {"sessionId": sid, "subjectId": str(subject_oid)}
    )
    gen1 = sockets._session_generations[sid]

    res = await sockets.stop_and_save_session(sid)
    assert res["ok"] is True
    assert sid not in sockets._session_generations
    assert sid not in sockets._session_save_locks
    assert sid not in sockets._session_lock_refs

    await sockets.handle_join_session(
        "t_mono", {"sessionId": sid, "subjectId": str(subject_oid)}
    )
    gen2 = sockets._session_generations[sid]
    assert gen2 != gen1
    assert gen2.split(":")[0] == gen1.split(":")[0]
    assert int(gen2.split(":")[1]) > int(gen1.split(":")[1])

    await sockets.stop_and_save_session(sid)
    assert sid not in sockets._session_generations


@pytest.mark.asyncio
async def test_stale_handle_end_session_after_cleanup_and_reuse_is_superseded(
    monkeypatch,
):
    """Suspended handle_end_session cannot touch a reused session after cleanup."""
    import asyncio
    from app.services import attendance_socket_service as sockets

    sid = "sess_stale_end"
    subject_oid = ObjectId()
    teacher_id = str(ObjectId())
    in_find_one = asyncio.Event()
    resume_find_one = asyncio.Event()
    pause_end_lookup = False

    class FakeSubjects:
        async def find_one(self, query, *args, **kwargs):
            if pause_end_lookup:
                in_find_one.set()
                await resume_find_one.wait()
            return {"_id": subject_oid, "professor_ids": [teacher_id]}

    class FakeDB:
        subjects = FakeSubjects()

    monkeypatch.setattr(sockets, "db", FakeDB())
    monkeypatch.setattr(sockets.sio, "enter_room", lambda *a, **kw: asyncio.sleep(0))
    monkeypatch.setattr(sockets.sio, "emit", lambda *a, **kw: asyncio.sleep(0))
    sockets._socket_users["t_stale"] = {"user_id": teacher_id, "role": "teacher"}

    await sockets.handle_join_session(
        "t_stale", {"sessionId": sid, "subjectId": str(subject_oid)}
    )
    gen1 = sockets._session_generations[sid]

    # Suspend stale handle_end_session inside db.subjects.find_one after capturing gen1.
    pause_end_lookup = True
    stale_task = asyncio.create_task(
        sockets.handle_end_session("t_stale", {"sessionId": sid})
    )
    await in_find_one.wait()
    pause_end_lookup = False

    # Close gen1 and assert full cleanup.
    res_close = await sockets.stop_and_save_session(sid)
    assert res_close["ok"] is True
    assert sid not in sockets._session_generations
    assert sid not in sockets._session_save_locks

    # Reuse sid -> must get gen2 > gen1.
    await sockets.handle_join_session(
        "t_stale", {"sessionId": sid, "subjectId": str(subject_oid)}
    )
    gen2 = sockets._session_generations[sid]
    assert gen2 != gen1
    assert int(gen2.split(":")[1]) > int(gen1.split(":")[1])
    new_scan = {"studentId": str(ObjectId()), "isProxy": False}
    sockets.active_sessions[sid].append(new_scan)

    # Resume stale handle_end_session; it must be rejected as superseded.
    resume_find_one.set()
    stale_res = await stale_task
    assert stale_res["ok"] is False
    assert stale_res["status"] == "superseded"
    assert sockets.active_sessions[sid] == [new_scan]
    assert sid in sockets.session_locations

    # Cleanup
    sockets.active_sessions[sid].clear()
    await sockets.stop_and_save_session(sid)


@pytest.mark.asyncio
async def test_concurrent_joins_share_single_generation(monkeypatch):
    """Two concurrent handle_join_session calls allocate only one generation."""
    import asyncio
    from app.services import attendance_socket_service as sockets

    sid = "sess_concurrent_join"
    subject_oid = ObjectId()
    teacher_id = str(ObjectId())
    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    enter_calls = 0

    class FakeSubjects:
        async def find_one(self, query, *args, **kwargs):
            return {"_id": subject_oid, "professor_ids": [teacher_id]}

    class FakeDB:
        subjects = FakeSubjects()

    async def gated_enter_room(client_sid, room):
        nonlocal enter_calls
        enter_calls += 1
        if enter_calls == 1:
            first_entered.set()
            await release_first.wait()

    monkeypatch.setattr(sockets, "db", FakeDB())
    monkeypatch.setattr(sockets.sio, "enter_room", gated_enter_room)
    monkeypatch.setattr(sockets.sio, "emit", lambda *a, **kw: asyncio.sleep(0))
    sockets._socket_users["t_j1"] = {"user_id": teacher_id, "role": "teacher"}
    sockets._socket_users["t_j2"] = {"user_id": teacher_id, "role": "teacher"}

    t1 = asyncio.create_task(
        sockets.handle_join_session(
            "t_j1", {"sessionId": sid, "subjectId": str(subject_oid)}
        )
    )
    await first_entered.wait()
    t2 = asyncio.create_task(
        sockets.handle_join_session(
            "t_j2", {"sessionId": sid, "subjectId": str(subject_oid)}
        )
    )
    await asyncio.sleep(0)

    gen_before = sockets._session_generations.get(sid)
    assert gen_before is None  # first call hasn't initialized yet while gated
    release_first.set()
    await asyncio.gather(t1, t2)

    gen_after = sockets._session_generations[sid]
    assert isinstance(gen_after, str) and ":" in gen_after
    # Only one generation increment occurred (not two).
    assert next(sockets._generation_counter) == int(gen_after.split(":")[1]) + 1
    assert sockets.active_sessions[sid] == []

    await sockets.stop_and_save_session(sid)
    assert sid not in sockets._session_generations


@pytest.mark.asyncio
async def test_repeated_lifecycle_stress_no_memory_leak(monkeypatch):
    """Creating and closing many unique sessions leaves no leaked dict entries."""
    import asyncio
    from app.services import attendance_socket_service as sockets

    subject_oid = ObjectId()
    teacher_id = str(ObjectId())

    class FakeSubjects:
        async def find_one(self, query, *args, **kwargs):
            return {"_id": subject_oid, "professor_ids": [teacher_id]}

    class FakeDB:
        subjects = FakeSubjects()

    monkeypatch.setattr(sockets, "db", FakeDB())
    monkeypatch.setattr(sockets.sio, "enter_room", lambda *a, **kw: asyncio.sleep(0))
    monkeypatch.setattr(sockets.sio, "emit", lambda *a, **kw: asyncio.sleep(0))
    sockets._socket_users["t_stress"] = {"user_id": teacher_id, "role": "teacher"}

    sids = [f"sess_stress_{i}" for i in range(50)]
    for sid in sids:
        await sockets.handle_join_session(
            "t_stress", {"sessionId": sid, "subjectId": str(subject_oid)}
        )
        res = await sockets.stop_and_save_session(sid)
        assert res["ok"] is True

    for sid in sids:
        assert sid not in sockets._session_generations
        assert sid not in sockets._session_save_locks
        assert sid not in sockets._session_lock_refs


@pytest.mark.asyncio
async def test_close_receipt_retry_auth_and_reuse_protection(monkeypatch):
    """Cached close receipt supports authorized retry, blocks unauthorized/reused/failed."""
    import asyncio
    from fastapi import HTTPException
    from app.services import attendance_socket_service as sockets

    subject_oid = ObjectId()
    owner_id = str(ObjectId())
    other_teacher_id = str(ObjectId())
    student_oid = ObjectId()

    class FakeSubjects:
        async def find_one(self, query, *args, **kwargs):
            return {"_id": subject_oid, "professor_ids": [owner_id]}

    class FakeDB:
        subjects = FakeSubjects()

    record_calls = 0

    async def fake_record_marks(*args, **kwargs):
        nonlocal record_calls
        record_calls += 1

    emitted = []

    async def fake_emit(ev, data, room=None):
        emitted.append((ev, data, room))

    monkeypatch.setattr(sockets, "db", FakeDB())
    monkeypatch.setattr(sockets, "record_marks", fake_record_marks)
    monkeypatch.setattr(sockets.sio, "enter_room", lambda *a, **kw: asyncio.sleep(0))
    monkeypatch.setattr(sockets.sio, "emit", fake_emit)
    sockets._closed_session_receipts.clear()
    sockets._socket_users["t_owner"] = {"user_id": owner_id, "role": "teacher"}
    sockets._socket_users["t_other"] = {"user_id": other_teacher_id, "role": "teacher"}

    sid = "sess_receipt_retry"
    await sockets.handle_join_session(
        "t_owner", {"sessionId": sid, "subjectId": str(subject_oid)}
    )
    joined_events = [d for ev, d, _ in emitted if ev == "session_joined"]
    gen1 = joined_events[-1]["generation"]
    assert isinstance(gen1, str) and ":" in gen1

    sockets.active_sessions[sid] = [
        {"studentId": str(student_oid), "isProxy": False, "schoolDay": "2026-01-06"}
    ]

    # 1. First end_session saves and removes active session, leaving close receipt.
    first = await sockets.handle_end_session(
        "t_owner", {"sessionId": sid, "generation": gen1}
    )
    assert first["ok"] is True
    assert first["status"] == "closed"
    assert record_calls == 1
    assert sid not in sockets.active_sessions
    assert sid not in sockets.session_locations

    # 2. Retry with same sessionId & generation returns cached receipt without re-writing.
    retry = await sockets.handle_end_session(
        "t_owner", {"sessionId": sid, "generation": gen1}
    )
    assert retry == first
    assert record_calls == 1

    # 3. Different unauthorized teacher cannot retrieve the close receipt.
    forbidden = await sockets.handle_end_session(
        "t_other", {"sessionId": sid, "generation": gen1}
    )
    assert forbidden["ok"] is False
    assert forbidden["status_code"] == 403

    # 4. Reusing same sessionId creates gen2; old gen1 retry returns superseded.
    await sockets.handle_join_session(
        "t_owner", {"sessionId": sid, "subjectId": str(subject_oid)}
    )
    gen2 = sockets._session_generations[sid]
    assert gen2 != gen1
    assert int(gen2.split(":")[1]) > int(gen1.split(":")[1])
    superseded = await sockets.handle_end_session(
        "t_owner", {"sessionId": sid, "generation": gen1}
    )
    assert superseded["ok"] is False
    assert superseded["status"] == "superseded"
    assert sid in sockets.session_locations

    # 5. Failed (409) save does NOT create a success receipt.
    async def failing_record_marks(*args, **kwargs):
        raise HTTPException(status_code=409, detail="Legacy conflict")

    sockets.active_sessions[sid] = [
        {"studentId": str(student_oid), "isProxy": False, "schoolDay": "2026-01-06"}
    ]
    monkeypatch.setattr(sockets, "record_marks", failing_record_marks)
    failed = await sockets.handle_end_session(
        "t_owner", {"sessionId": sid, "generation": gen2}
    )
    assert failed["ok"] is False
    assert failed["status"] == "reconciliation_pending"
    assert (sid, gen2) not in sockets._closed_session_receipts

    # Cleanup
    sockets.active_sessions.pop(sid, None)
    sockets.session_locations.pop(sid, None)
    sockets._session_generations.pop(sid, None)


@pytest.mark.asyncio
async def test_concurrent_repeated_close_requests_do_not_duplicate_writes(monkeypatch):
    """Concurrent stop_and_save_session calls with same generation write once."""
    import asyncio
    from app.services import attendance_socket_service as sockets

    sid = "sess_concurrent_receipt"
    subject_oid = ObjectId()
    owner_id = str(ObjectId())
    sockets._closed_session_receipts.clear()
    sockets.active_sessions[sid] = [
        {"studentId": str(ObjectId()), "isProxy": False, "schoolDay": "2026-01-06"}
    ]
    sockets.session_locations[sid] = {
        "lat": 0.0,
        "lon": 0.0,
        "subjectId": str(subject_oid),
        "teacher_id": owner_id,
    }
    gen = sockets._next_generation_id()
    sockets._session_generations[sid] = gen

    write_count = 0

    async def slow_save_unlocked(session_id):
        nonlocal write_count
        write_count += 1
        await asyncio.sleep(0.05)
        sockets.active_sessions.get(session_id, []).clear()
        return 1

    monkeypatch.setattr(sockets, "_save_buffer_unlocked", slow_save_unlocked)

    r1, r2 = await asyncio.gather(
        sockets.stop_and_save_session(sid, expected_generation=gen),
        sockets.stop_and_save_session(sid, expected_generation=gen),
    )
    assert r1["ok"] is True and r2["ok"] is True
    assert write_count == 1
    assert (sid, gen) in sockets._closed_session_receipts


@pytest.mark.asyncio
async def test_join_session_returns_generation_and_receipt_pruning(monkeypatch):
    """join_session ack returns generation idempotently; _prune_close_receipts bounds cache."""
    import asyncio
    from app.services import attendance_socket_service as sockets

    subject_oid = ObjectId()
    owner_id = str(ObjectId())
    sid = "sess_join_ack_gen"

    class FakeSubjects:
        async def find_one(self, query, *args, **kwargs):
            return {"_id": subject_oid, "professor_ids": [owner_id]}

    class FakeDB:
        subjects = FakeSubjects()

    monkeypatch.setattr(sockets, "db", FakeDB())
    monkeypatch.setattr(sockets.sio, "enter_room", lambda *a, **kw: asyncio.sleep(0))
    monkeypatch.setattr(sockets.sio, "emit", lambda *a, **kw: asyncio.sleep(0))
    sockets._socket_users["t_join_ack"] = {"user_id": owner_id, "role": "teacher"}
    sockets.active_sessions.pop(sid, None)
    sockets.session_locations.pop(sid, None)
    sockets._session_generations.pop(sid, None)

    ack1 = await sockets.handle_join_session(
        "t_join_ack", {"sessionId": sid, "subjectId": str(subject_oid)}
    )
    ack2 = await sockets.handle_join_session(
        "t_join_ack", {"sessionId": sid, "subjectId": str(subject_oid)}
    )
    assert ack1["ok"] is True and ack2["ok"] is True
    assert ack1["generation"] == ack2["generation"]

    sockets._closed_session_receipts.clear()
    sockets._closed_session_receipts[("expired", 1)] = {
        "closed_at": 0.0,
        "result": {"ok": True},
    }
    sockets._closed_session_receipts[("fresh", 2)] = {
        "closed_at": 1000.0,
        "result": {"ok": True},
    }
    sockets._prune_close_receipts(now=1000.0)
    assert ("expired", 1) not in sockets._closed_session_receipts
    assert ("fresh", 2) in sockets._closed_session_receipts

    # Cleanup
    sockets._closed_session_receipts.clear()
    sockets.active_sessions.pop(sid, None)
    sockets.session_locations.pop(sid, None)
    sockets._session_generations.pop(sid, None)


@pytest.mark.asyncio
async def test_generation_epoch_isolates_across_process_restarts(monkeypatch):
    """Different process epochs with the same counter value produce distinct generations."""
    import asyncio
    from itertools import count
    from app.services import attendance_socket_service as sockets

    subject_oid = ObjectId()
    owner_id = str(ObjectId())
    sid = "sess_restart_epoch"

    class FakeSubjects:
        async def find_one(self, query, *args, **kwargs):
            return {"_id": subject_oid, "professor_ids": [owner_id]}

    class FakeDB:
        subjects = FakeSubjects()

    monkeypatch.setattr(sockets, "db", FakeDB())
    monkeypatch.setattr(sockets.sio, "enter_room", lambda *a, **kw: asyncio.sleep(0))
    monkeypatch.setattr(sockets.sio, "emit", lambda *a, **kw: asyncio.sleep(0))
    sockets._socket_users["t_epoch"] = {"user_id": owner_id, "role": "teacher"}
    sockets.active_sessions.pop(sid, None)
    sockets.session_locations.pop(sid, None)
    sockets._session_generations.pop(sid, None)

    monkeypatch.setattr(sockets, "_GENERATION_EPOCH", "epoch_one")
    monkeypatch.setattr(sockets, "_generation_counter", count(1))
    ack1 = await sockets.handle_join_session(
        "t_epoch", {"sessionId": sid, "subjectId": str(subject_oid)}
    )
    assert ack1["generation"] == "epoch_one:1"
    await sockets.stop_and_save_session(sid)

    # Simulate process restart: new random epoch, counter resets to 1.
    monkeypatch.setattr(sockets, "_GENERATION_EPOCH", "epoch_two")
    monkeypatch.setattr(sockets, "_generation_counter", count(1))
    ack2 = await sockets.handle_join_session(
        "t_epoch", {"sessionId": sid, "subjectId": str(subject_oid)}
    )
    assert ack2["generation"] == "epoch_two:1"
    assert ack2["generation"] != ack1["generation"]

    # Old-epoch retry cannot close the restarted lifecycle.
    stale = await sockets.handle_end_session(
        "t_epoch", {"sessionId": sid, "generation": ack1["generation"]}
    )
    assert stale["ok"] is False
    assert stale["status"] == "superseded"
    assert sid in sockets.session_locations

    await sockets.stop_and_save_session(sid)
    sockets._closed_session_receipts.clear()
