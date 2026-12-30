"""Check the projected counts against the student-facing HTTP endpoints."""

import asyncio
import csv
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from bson import ObjectId

from app.utils.school_time import school_today

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def roster(db, login_teacher, student_token_header, live_qr, monkeypatch):
    from app.services import qr_service

    monkeypatch.setattr(qr_service, "qr_attendance_col", db.qr_attendance)
    from app.services.attendance_device_service import ACTIVE, credential_id_hash

    teacher, subject, student = ObjectId(), ObjectId(), ObjectId()
    live_qr(subject, owner=teacher)
    cred_id = "roster-qr-cred"
    await db.users.insert_one(
        {
            "_id": student,
            "role": "student",
            "name": "Sam",
            "webauthn_credentials": [{"credential_id": cred_id, "status": ACTIVE}],
        }
    )
    await db.attendance_device_credentials.insert_one(
        {
            "user_id": student,
            "credential_id": cred_id,
            "credential_id_hash": credential_id_hash(cred_id),
            "status": ACTIVE,
        }
    )
    await db.students.insert_one({"userId": student, "subjects": [subject]})
    await db.subjects.insert_one(
        {
            "_id": subject,
            "professor_ids": [teacher],
            "students": [{"student_id": student, "verified": True, "attendance": {}}],
        }
    )
    return (
        subject,
        student,
        await login_teacher(teacher),
        student_token_header(str(student)),
    )


async def confirm(client, roster, present, day=None):
    subject, student, headers, _ = roster
    response = await client.post(
        "/attendance/confirm",
        headers=headers,
        json={
            "subject_id": str(subject),
            "date": day or school_today().isoformat(),
            "present_students": [str(student)] if present else [],
            "absent_students": [] if present else [str(student)],
        },
    )
    assert response.status_code == 200, response.text


async def scan(client, roster, *, signed=False):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    subject, _, teacher, headers = roster
    generated = await client.get(
        "/qr/generate",
        headers=teacher,
        params={
            "course_id": str(subject),
            "session_id": "class",
            "generation": "test:1",
        },
    )
    assert generated.status_code == 200, generated.text
    token = generated.json()["qr_token"]
    with (
        patch(
            "app.api.routes.attendance.parse_authentication_credential_json",
            return_value=SimpleNamespace(id="roster-qr-cred"),
        ),
        patch("app.api.routes.attendance.verify_auth_response", new_callable=AsyncMock),
    ):
        if signed:
            return await client.post(
                "/attendance/qr-mark",
                headers=headers,
                json={
                    "qr_token": token,
                    "location": {"lat": 0, "lng": 0},
                    "webauthn_credential": {"id": "roster-qr-cred"},
                },
            )
        return await client.post(
            "/attendance/mark-qr",
            headers=headers,
            json={
                "subjectId": str(subject),
                "date": datetime.now(timezone.utc).isoformat(),
                "sessionId": "class",
                "token": token,
                "latitude": 0,
                "longitude": 0,
                "webauthn_credential": {"id": "roster-qr-cred"},
            },
        )


async def check_totals(client, db, roster, present, total=1):
    subject, _, _, headers = roster
    profile = await client.get("/students/me/profile", headers=headers)
    subjects = await client.get("/students/me/subjects", headers=headers)
    assert profile.status_code == subjects.status_code == 200
    summary = profile.json()["attendance"]
    course = subjects.json()[0]
    daily = await db.attendance_daily.find_one({"subjectId": subject})
    days = list(daily["daily"].values()) if daily else []
    actual = {
        "subjects": (course["attended"], course["total"]),
        "profile": (summary["present"], summary["total_classes"]),
        "daily": (sum(d["present"] for d in days), sum(d["total"] for d in days)),
    }
    assert actual == dict.fromkeys(actual, (present, total))
    assert summary["absent"] == sum(d["absent"] for d in days) == total - present


async def test_profile_matches_confirmed_subject(client, db, roster):
    await confirm(client, roster, True)
    await check_totals(client, db, roster, 1)


async def test_correct_then_repeat_and_reverse(client, db, roster):
    await confirm(client, roster, True)
    await confirm(client, roster, False)
    await confirm(client, roster, False)
    await check_totals(client, db, roster, 0)
    await confirm(client, roster, True)
    await check_totals(client, db, roster, 1)


async def test_replay_older_day_after_newer_confirmation(client, db, roster):
    for day in ("2026-01-01", "2026-01-02", "2026-01-01"):
        await confirm(client, roster, True, day)
    await check_totals(client, db, roster, 2, 2)


async def test_qr_then_teacher_correction(client, db, roster):
    response = await scan(client, roster)
    assert response.status_code == 200, response.text
    await check_totals(client, db, roster, 1)
    assert (await scan(client, roster)).status_code == 409
    await confirm(client, roster, False)
    await check_totals(client, db, roster, 0)


async def test_concurrent_scans(client, db, roster):
    results = await asyncio.gather(scan(client, roster), scan(client, roster))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert await db.attendance.count_documents({}) == 1
    await check_totals(client, db, roster, 1)


async def test_signed_qr_and_socket_do_not_override_teacher(
    client, db, roster, monkeypatch
):
    from app.services import attendance_socket_service as sockets

    subject, student, _, _ = roster
    response = await scan(client, roster, signed=True)
    assert response.status_code == 200, response.text
    await check_totals(client, db, roster, 1)
    await confirm(client, roster, False)
    monkeypatch.setitem(
        sockets.active_sessions,
        "replay",
        [{"subjectId": str(subject), "studentId": str(student), "isProxy": False}],
    )
    result = await sockets.stop_and_save_session("replay")
    assert result["message"] == "Session closed"
    await check_totals(client, db, roster, 0)


async def test_failure_rolls_back_all_writes(db, roster, monkeypatch):
    from app.services import attendance_ledger as ledger

    async def fail(**kwargs):
        raise RuntimeError("simulated failure")

    subject, student, _, _ = roster
    monkeypatch.setattr(ledger, "save_daily_summary", fail)
    with pytest.raises(RuntimeError, match="simulated failure"):
        await ledger.record_marks(db, subject, "2026-01-01", {student: True})
    for collection in (db.attendance, db.attendance_logs, db.attendance_daily):
        assert await collection.count_documents({}) == 0
    assert (await db.subjects.find_one({}))["students"][0]["attendance"] == {}


async def test_reports_and_analytics_after_log_expiry(client, db, roster):
    subject, _, teacher, _ = roster
    await confirm(client, roster, True, "2026-01-01")
    await confirm(client, roster, False, "2026-01-02")
    await db.attendance_logs.delete_many({})
    await confirm(client, roster, True, "2026-01-01")
    await check_totals(client, db, roster, 1, 2)
    analytics = await client.get(f"/analytics/subject/{subject}", headers=teacher)
    assert analytics.status_code == 200, analytics.text
    assert analytics.json()["attendance"] == 50
    for params, totals in [
        ({}, ["2", "1"]),
        ({"end_date": "2026-01-01"}, ["1", "1"]),
        ({"start_date": "2026-01-02"}, ["1", "0"]),
    ]:
        response = await client.get(
            "/reports/export/csv",
            headers=teacher,
            params={"subject_id": str(subject), **params},
        )
        assert response.status_code == 200, response.text
        assert list(csv.reader(response.text.splitlines()))[-1][2:4] == totals


async def test_partial_roster_then_confirm_without_date(client, db, roster):
    subject, _, teacher, _ = roster
    second = ObjectId()
    await db.subjects.update_one(
        {"_id": subject}, {"$push": {"students": {"student_id": second}}}
    )
    await confirm(client, roster, True)
    await check_totals(client, db, roster, 1)
    response = await client.post(
        "/attendance/confirm",
        headers=teacher,
        json={
            "subject_id": str(subject),
            "present_students": [],
            "absent_students": [str(second)],
        },
    )
    assert response.status_code == 200
    daily = (await db.attendance_daily.find_one({}))["daily"][
        school_today().isoformat()
    ]
    assert (daily["present"], daily["absent"], daily["total"]) == (1, 1, 2)


@pytest.mark.parametrize("conflict", [False, True])
async def test_safe_backfill_is_repeatable(db, roster, conflict):
    from scripts.reconcile_attendance import reconcile

    subject, _, _, _ = roster
    records = [{"date": "2026-01-01", "status": "Present"}]
    if conflict:
        records.append({"date": "2026-01-01", "status": "Absent"})
    await db.subjects.update_one(
        {"_id": subject},
        {
            "$set": {
                "students.0.attendanceRecords": records,
                "students.0.attendance": {"present": 1, "absent": 0, "total": 1},
            }
        },
    )
    before = await db.subjects.find_one({})
    report = await reconcile(db, subject)
    assert report["candidate_marks"] == 1
    assert bool(report["conflicts"]) == conflict
    assert await db.attendance.count_documents({}) == 0
    assert await db.attendance_daily.count_documents({}) == 0
    assert await db.subjects.find_one({}) == before
    result = await reconcile(db, subject, apply=True)
    assert result["applied"] == (not conflict)
    assert await db.attendance.count_documents({}) == int(not conflict)
    assert await db.attendance_daily.count_documents({}) == int(not conflict)
    again = await reconcile(db, subject, apply=True)
    assert not again["applied"]
    if not conflict:
        assert again["candidate_marks"] == 0
        assert not again["conflicts"]


async def test_socket_day_survives_later_flush(client, db, roster, monkeypatch):
    from app.services import attendance_socket_service as sockets

    subject, student, _, _ = roster
    scan_data = {
        "subjectId": str(subject),
        "studentId": str(student),
        "isProxy": True,
        "schoolDay": "2026-01-04",
    }
    monkeypatch.setitem(sockets.active_sessions, "late", [scan_data])
    await sockets.flush_attendance_data()
    mark = await db.attendance.find_one({})
    assert mark["date"] == "2026-01-04"
    await check_totals(client, db, roster, 0)
    await confirm(client, roster, True, "2026-01-04")
    await check_totals(client, db, roster, 1)


async def test_face_result_requires_confirmation(client, db, roster, monkeypatch):
    from unittest.mock import AsyncMock

    from app.api.routes.attendance import ml_client

    subject, student, teacher, _ = roster
    await db.students.update_one(
        {"userId": student},
        {"$set": {"verified": True, "name": "Sam", "face_embeddings": [[0.1]]}},
    )
    monkeypatch.setattr(
        ml_client,
        "detect_faces",
        AsyncMock(return_value={"success": True, "faces": [{"embedding": [0.1]}]}),
    )
    match = {"student_id": str(student), "distance": 0.1, "status": "present"}
    monkeypatch.setattr(
        ml_client,
        "batch_match",
        AsyncMock(return_value={"success": True, "matches": [match]}),
    )
    response = await client.post(
        "/attendance/mark",
        headers={**teacher, "X-Device-ID": "fixture"},
        json={"subject_id": str(subject), "image": "dGVzdA=="},
    )
    assert response.status_code == 200, response.text
    face = response.json()["faces"][0]
    assert face["status"] == "present"
    assert face["student"]["id"] == str(student)
    assert await db.attendance.count_documents({}) == 0
    await confirm(client, roster, True)
    assert (await scan(client, roster)).status_code == 409
    await check_totals(client, db, roster, 1)


async def test_qr_audit_survives_correction_without_token(client, db, roster):
    assert (await scan(client, roster)).status_code == 200
    assert (await scan(client, roster)).status_code == 409
    await confirm(client, roster, False)
    first, correction = (await db.attendance_logs.find_one({}))["students"]
    assert first["sessionId"] == "class"
    assert first["isProxy"] is False
    assert first["distance"] == first["latitude"] == first["longitude"] == 0
    assert "token" not in first
    assert "sessionId" not in correction
    assert correction["present"] is False


async def test_buffered_scan_audit(db, roster, monkeypatch):
    from app.services import attendance_socket_service as sockets

    subject, student, _, _ = roster
    stamp = "2026-01-04T20:00:00+00:00"
    scan_data = {
        "subjectId": str(subject),
        "studentId": str(student),
        "schoolDay": "2026-01-05",
        "timestamp": stamp,
        "location": {"lat": 1.25, "lon": 2.5},
        "isProxy": True,
        "distance": 125.75,
    }
    monkeypatch.setitem(sockets.active_sessions, "room", [scan_data])
    await sockets.stop_and_save_session("room")
    (event,) = (await db.attendance_logs.find_one({}))["students"]
    assert event["scanTime"] == stamp
    assert event["sessionId"] == "room"
    assert event["isProxy"] is True and event["present"] is False
    assert event["distance"] == 125.75
    assert (event["latitude"], event["longitude"]) == (1.25, 2.5)


async def test_reconcile_replaces_legacy_period_zero_and_preserves_nonzero_periods(
    client, db, roster
):
    from scripts.reconcile_attendance import reconcile

    subject, student, _, _ = roster
    legacy_id = ObjectId()
    period1_id = ObjectId()
    await db.attendance.insert_many(
        [
            {
                "_id": legacy_id,
                "subject_id": subject,
                "class_id": subject,
                "student_id": student,
                "date": "2026-01-01",
                "period": 0,
                "present": True,
            },
            {
                "_id": period1_id,
                "subject_id": subject,
                "class_id": subject,
                "student_id": student,
                "date": "2026-01-01",
                "period": 1,
                "present": False,
            },
        ]
    )
    await db.subjects.update_one(
        {"_id": subject},
        {"$set": {"students.0.attendance": {"present": 1, "absent": 0, "total": 1}}},
    )

    dry = await reconcile(db, subject, apply=False)
    assert dry["legacy_replaced"] == 1
    assert dry["candidate_marks"] == 1
    assert dry["period_records"] == 1
    assert await db.attendance.find_one({"_id": legacy_id}) is not None

    applied = await reconcile(db, subject, apply=True)
    assert applied["applied"] is True
    assert applied["legacy_replaced"] == 1
    assert await db.attendance.find_one({"_id": legacy_id}) is None
    assert await db.attendance.find_one({"_id": period1_id}) is not None
    assert (
        await db.attendance.find_one({"_id": f"day:{subject}:{student}:2026-01-01"})
    )["present"] is True

    # Rerun is idempotent
    again = await reconcile(db, subject, apply=True)
    assert again["applied"] is False
    assert again["legacy_replaced"] == 0

    # record_marks can now update that day cleanly
    await confirm(client, roster, False, "2026-01-01")
    await check_totals(client, db, roster, 0, 1)


async def test_reconcile_transaction_failure_restores_legacy_row(
    db, roster, monkeypatch
):
    from unittest.mock import AsyncMock

    from scripts import reconcile_attendance as rec

    subject, student, _, _ = roster
    legacy_id = ObjectId()
    await db.attendance.insert_one(
        {
            "_id": legacy_id,
            "subject_id": subject,
            "class_id": subject,
            "student_id": student,
            "date": "2026-01-01",
            "period": 0,
            "present": True,
        }
    )
    await db.subjects.update_one(
        {"_id": subject},
        {"$set": {"students.0.attendance": {"present": 1, "absent": 0, "total": 1}}},
    )
    monkeypatch.setattr(
        rec, "save_daily_summary", AsyncMock(side_effect=RuntimeError("abort txn"))
    )
    with pytest.raises(RuntimeError, match="abort txn"):
        await rec.reconcile(db, subject, apply=True)

    # Original legacy row must still exist and canonical row must not
    assert await db.attendance.find_one({"_id": legacy_id}) is not None
    assert (
        await db.attendance.find_one({"_id": f"day:{subject}:{student}:2026-01-01"})
        is None
    )


async def test_reconcile_counter_repair_preserves_db_counters_without_completeness_proof(
    db, roster
):
    from scripts.reconcile_attendance import reconcile

    subject, student, _, _ = roster
    # Case 1: Incomplete history (aggregate-only day) must preserve existing counter in DB
    await db.subjects.update_one(
        {"_id": subject},
        {"$set": {"students.0.attendance": {"present": 7, "absent": 2, "total": 9}}},
    )
    await db.attendance_daily.insert_one(
        {
            "subjectId": subject,
            "daily": {"2025-12-01": {"present": 1, "absent": 0, "total": 1}},
        }
    )
    refused = await reconcile(db, subject, apply=True, repair_counters=True)
    assert refused["applied"] is False
    assert refused["counters_repaired"] is False
    assert refused["refused_counter_repairs"] == [str(student)]
    doc = await db.subjects.find_one({"_id": subject})
    assert doc["students"][0]["attendance"] == {"present": 7, "absent": 2, "total": 9}

    # Case 2: Stored {present: 4, absent: 1, total: 5} with 6 available records (5P, 1A)
    # must still refuse repair and preserve DB counters because no completeness contract exists.
    await db.attendance_daily.delete_many({})
    await db.subjects.update_one(
        {"_id": subject},
        {
            "$set": {
                "students.0.attendance": {"present": 4, "absent": 1, "total": 5},
                "students.0.attendanceRecords": [
                    {
                        "date": f"2026-01-{i + 1:02d}",
                        "status": "Present" if i < 5 else "Absent",
                    }
                    for i in range(6)
                ],
            }
        },
    )
    refused_up = await reconcile(db, subject, apply=True, repair_counters=True)
    assert refused_up["applied"] is False
    assert refused_up["counters_repaired"] is False
    assert refused_up["refused_counter_repairs"] == [str(student)]
    assert any("completeness contract" in c for c in refused_up["conflicts"])
    doc_after = await db.subjects.find_one({"_id": subject})
    assert doc_after["students"][0]["attendance"] == {
        "present": 4,
        "absent": 1,
        "total": 5,
    }


async def test_socket_409_retains_scan_until_reconciled_then_retries_once(
    db, roster, monkeypatch
):
    from app.services import attendance_socket_service as sockets

    subject, student, _, _ = roster
    # Unreconciled daily summary triggers 409 in record_marks
    await db.attendance_daily.insert_one(
        {
            "subjectId": subject,
            "daily": {"2026-01-05": {"present": 1, "absent": 0, "total": 1}},
        }
    )
    scan_data = {
        "subjectId": str(subject),
        "studentId": str(student),
        "schoolDay": "2026-01-05",
        "isProxy": False,
    }
    monkeypatch.setitem(sockets.active_sessions, "s409", [scan_data])
    monkeypatch.setitem(
        sockets.session_locations,
        "s409",
        {"subjectId": str(subject), "lat": 0, "lon": 0},
    )

    first = await sockets.stop_and_save_session("s409")
    assert first["message"] == "Session not saved"
    assert first["status_code"] == 409
    assert sockets.active_sessions["s409"] == [scan_data]
    assert await db.attendance.count_documents({}) == 0

    # Clear legacy blocker, retry succeeds once and clears buffer
    await db.attendance_daily.delete_many({})
    second = await sockets.stop_and_save_session("s409")
    assert second["message"] == "Session closed"
    assert "s409" not in sockets.active_sessions
    assert await db.attendance.count_documents({}) == 1


async def test_confirm_preserve_existing_present_against_real_ledger(
    client, db, roster
):
    from bson import ObjectId

    subject, present_student, teacher, _ = roster
    absent_student = ObjectId()
    await db.subjects.update_one(
        {"_id": subject},
        {
            "$push": {
                "students": {
                    "student_id": absent_student,
                    "attendance": {"present": 0, "absent": 0, "total": 0},
                }
            }
        },
    )

    # 1. Persist present_student as present on 2026-01-06 via canonical ledger.
    await confirm(client, roster, True, "2026-01-06")

    # 2. Confirm with preserve_existing_present=True submitting present_student as absent.
    res = await client.post(
        "/attendance/confirm",
        headers=teacher,
        json={
            "subject_id": str(subject),
            "date": "2026-01-06",
            "present_students": [],
            "absent_students": [str(present_student), str(absent_student)],
            "preserve_existing_present": True,
        },
    )
    assert res.status_code == 200, res.text

    # present_student remains present=True; absent_student is recorded absent=False.
    p_doc = await db.attendance.find_one(
        {"subject_id": subject, "student_id": present_student, "date": "2026-01-06"}
    )
    a_doc = await db.attendance.find_one(
        {"subject_id": subject, "student_id": absent_student, "date": "2026-01-06"}
    )
    assert p_doc is not None and p_doc["present"] is True
    assert a_doc is not None and a_doc["present"] is False

    daily = await db.attendance_daily.find_one({"subjectId": subject})
    day_summary = daily["daily"]["2026-01-06"]
    assert day_summary["present"] == 1
    assert day_summary["absent"] == 1
    assert day_summary["total"] == 2
    assert day_summary["percentage"] == 50.0

    subj_doc = await db.subjects.find_one({"_id": subject})
    by_sid = {s["student_id"]: s["attendance"] for s in subj_doc["students"]}
    assert by_sid[present_student]["present"] == 1
    assert by_sid[present_student]["absent"] == 0
    assert by_sid[present_student]["total"] == 1
    assert by_sid[present_student]["percentage"] == 100.0
    assert by_sid[absent_student]["present"] == 0
    assert by_sid[absent_student]["absent"] == 1
    assert by_sid[absent_student]["total"] == 1
    assert by_sid[absent_student]["percentage"] == 0.0

    # 3. Default preserve_existing_present=False still allows intentional correction.
    res2 = await client.post(
        "/attendance/confirm",
        headers=teacher,
        json={
            "subject_id": str(subject),
            "date": "2026-01-06",
            "present_students": [],
            "absent_students": [str(present_student)],
        },
    )
    assert res2.status_code == 200, res2.text
    p_doc_after = await db.attendance.find_one(
        {"subject_id": subject, "student_id": present_student, "date": "2026-01-06"}
    )
    assert p_doc_after["present"] is False
    subj_doc_after = await db.subjects.find_one({"_id": subject})
    by_sid_after = {
        s["student_id"]: s["attendance"] for s in subj_doc_after["students"]
    }
    assert by_sid_after[present_student]["present"] == 0
    assert by_sid_after[present_student]["absent"] == 1
    assert by_sid_after[present_student]["total"] == 1
    assert by_sid_after[present_student]["percentage"] == 0.0
