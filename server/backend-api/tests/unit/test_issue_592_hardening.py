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
