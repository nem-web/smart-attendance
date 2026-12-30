"""Attendance must be saved and read under the school's date, not the server's."""

from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.api.routes import analytics, attendance, teacher_settings
from app.schemas.attendance import QRAttendanceRequest
from app.services import attendance_socket_service as sockets
from app.services import qr_service
from app.utils.school_time import school_now, school_today

# 20:00 UTC on Sunday is already 01:30 on Monday in the school's time zone.
NOW_UTC = datetime(2026, 1, 4, 20, 0, tzinfo=timezone.utc)
SCHOOL_DATE = "2026-01-05"

SUBJECT = ObjectId()
STUDENT = ObjectId()
TEACHER = ObjectId()


class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW_UTC.astimezone(tz)


@pytest.fixture(autouse=True)
def frozen_time(monkeypatch):
    monkeypatch.setenv("SCHOOL_TIMEZONE", "Asia/Kolkata")
    monkeypatch.setattr("app.utils.school_time.datetime", FrozenDatetime)


def cursor(*docs):
    return MagicMock(to_list=AsyncMock(return_value=list(docs)))


def test_today_is_the_date_at_the_school():
    assert school_now().isoformat() == "2026-01-05T01:30:00+05:30"
    assert school_today() == date(2026, 1, 5)


def test_time_zone_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("SCHOOL_TIMEZONE", "America/New_York")
    assert school_now().isoformat() == "2026-01-04T15:00:00-05:00"
    assert school_today() == date(2026, 1, 4)


def test_unknown_or_missing_time_zone_falls_back_to_the_default(monkeypatch):
    monkeypatch.setenv("SCHOOL_TIMEZONE", "Mars/Base")
    assert school_today() == date(2026, 1, 5)
    monkeypatch.delenv("SCHOOL_TIMEZONE")
    assert school_today() == date(2026, 1, 5)


@pytest.mark.asyncio
@pytest.mark.parametrize("save", ["flush", "stop"])
async def test_live_sessions_are_saved_under_the_school_date(save):
    scan = {
        "studentId": str(STUDENT),
        "subjectId": str(SUBJECT),
        "timestamp": NOW_UTC.isoformat(),
        "location": {"lat": 0.0, "lon": 0.0},
        "distance": 0.0,
        "isProxy": False,
    }
    db = MagicMock()
    write = AsyncMock()
    with (
        patch.object(sockets, "db", db),
        patch.object(sockets, "record_marks", write),
        patch.dict(sockets.active_sessions, {"session": [scan]}, clear=True),
    ):
        if save == "flush":
            await sockets.flush_attendance_data()
        else:
            await sockets.stop_and_save_session("session")

    write.assert_awaited_once_with(
        db, SUBJECT, SCHOOL_DATE, {STUDENT: True}, method="socket", scan_audit=ANY
    )


async def mark_qr(db, qr_date, log=None):
    payload = QRAttendanceRequest(
        subjectId=str(SUBJECT),
        date=qr_date,
        sessionId="session",
        token="token",
        latitude=0,
        longitude=0,
        webauthn_credential={"id": "cred-1"},
    )
    with (
        patch.object(attendance, "db", db),
        patch.object(attendance, "record_marks", log or AsyncMock()),
        patch.object(sockets, "sio", MagicMock(emit=AsyncMock())),
        patch.object(
            attendance,
            "parse_authentication_credential_json",
            return_value=SimpleNamespace(id="cred-1"),
        ),
        patch(
            "app.services.attendance_device_service.is_registry_active",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch.object(attendance, "verify_auth_response", AsyncMock()),
    ):
        await attendance.mark_attendance_qr.__wrapped__(
            payload,
            MagicMock(headers={}),
            MagicMock(),
            {"id": str(STUDENT), "role": "student"},
        )


@pytest.mark.asyncio
async def test_qr_attendance_is_saved_under_the_school_date(mock_qr_scan):
    db = MagicMock()
    db.users.find_one = AsyncMock(return_value={"_id": STUDENT})
    db.students.find_one = AsyncMock(return_value=None)
    db.subjects.find_one = AsyncMock(return_value={"_id": SUBJECT})
    write = AsyncMock()
    payload = QRAttendanceRequest(
        subjectId=str(SUBJECT),
        date=NOW_UTC.isoformat(),
        sessionId="session",
        token=mock_qr_scan(db, SUBJECT, STUDENT, "session"),
        latitude=0,
        longitude=0,
        webauthn_credential={"id": "cred-1"},
    )
    with (
        patch.object(attendance, "db", db),
        patch.object(qr_service, "record_marks", write),
        patch.object(sockets, "sio", MagicMock(emit=AsyncMock())),
        patch.object(
            attendance,
            "parse_authentication_credential_json",
            return_value=SimpleNamespace(id="cred-1"),
        ),
        patch(
            "app.services.attendance_device_service.is_registry_active",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch.object(attendance, "verify_auth_response", AsyncMock()),
    ):
        await attendance.mark_attendance_qr.__wrapped__(
            payload,
            MagicMock(headers={}),
            MagicMock(),
            {"id": str(STUDENT), "role": "student"},
        )

    write.assert_awaited_once_with(
        db,
        SUBJECT,
        SCHOOL_DATE,
        {STUDENT: True},
        method="signed_qr",
        scan_audit=ANY,
        qr_receipt=ANY,
    )


@pytest.mark.asyncio
async def test_qr_code_from_yesterday_at_the_school_is_rejected():
    db = MagicMock()
    db.users.find_one = AsyncMock(return_value={"_id": STUDENT})
    # 23:59 on Sunday at the school. In UTC it is the same day as NOW_UTC.
    with pytest.raises(HTTPException, match="not from today"):
        await mark_qr(db, "2026-01-04T18:29:00.000Z")


@pytest.mark.asyncio
async def test_signed_qr_attendance_uses_the_school_date(monkeypatch, live_qr):
    collection = MagicMock(find_one=AsyncMock(return_value={"_id": 1}))
    monkeypatch.setattr(qr_service, "qr_attendance_col", collection)
    with pytest.raises(HTTPException, match="already marked"):
        await qr_service.validate_qr_and_mark(live_qr(SUBJECT), str(STUDENT))
    assert collection.find_one.await_args.args[0]["date"] == SCHOOL_DATE


@pytest.mark.asyncio
async def test_dashboard_reads_the_school_date_and_week():
    db = MagicMock()
    db.subjects.find.return_value = cursor({"_id": SUBJECT})
    db.attendance_daily.aggregate.side_effect = lambda pipeline: cursor()
    with patch.object(analytics, "db", db):
        await analytics.get_dashboard_stats({"id": str(TEACHER), "role": "teacher"})

    today, yesterday, week, previous_week = [
        c.args[0] for c in db.attendance_daily.aggregate.call_args_list
    ]
    assert today[3] == {"$match": {"daily_entries.k": {"$in": [SCHOOL_DATE]}}}
    assert yesterday[3] == {"$match": {"daily_entries.k": {"$in": ["2026-01-04"]}}}
    # Monday at the school starts a new week, although it is still Sunday in UTC
    assert week[3] == {"$match": {"daily_entries.k": {"$in": [SCHOOL_DATE]}}}
    assert previous_week[3] == {"$match": {"daily_entries.k": {"$in": ["2025-12-29"]}}}


@pytest.mark.asyncio
async def test_student_trends_use_the_school_week():
    async def present_once(pipeline):
        if SCHOOL_DATE in pipeline[0]["$match"]["date"]["$in"]:
            yield {"_id": STUDENT, "count": 1, "total": 1}

    db = MagicMock()
    db.subjects.find_one = AsyncMock(
        return_value={"students": [{"student_id": STUDENT}]}
    )
    db.attendance_daily.find_one = AsyncMock(
        return_value={"daily": {"2026-01-02": {}, SCHOOL_DATE: {}}}
    )
    db.attendance.aggregate = present_once
    with patch.object(teacher_settings, "db", db):
        trends = await teacher_settings.get_students_attendance_trends(
            str(SUBJECT), {"id": str(TEACHER)}
        )

    assert trends[str(STUDENT)] == {
        "trend": 100.0,
        "current_percentage": 100.0,
        "previous_percentage": 0.0,
    }


async def trend(**dates):
    db = MagicMock()
    db.subjects.find.return_value = cursor({"_id": SUBJECT})
    db.attendance_daily.aggregate.return_value = cursor()
    params = {"classId": None, "dateFrom": None, "dateTo": None, **dates}
    with patch.object(analytics, "db", db):
        result = await analytics.get_attendance_trend(
            **params, current_user={"id": str(TEACHER), "role": "teacher"}
        )
    pipeline = db.attendance_daily.aggregate.call_args.args[0]
    assert pipeline[4]["$match"]["dateStr"] == {
        "$gte": result["dateFrom"],
        "$lte": result["dateTo"],
    }
    return result["dateFrom"], result["dateTo"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "time_zone, week",
    [
        ("Asia/Kolkata", ("2026-01-05", "2026-01-11")),  # already Monday
        ("America/New_York", ("2025-12-29", "2026-01-04")),  # still Sunday
    ],
)
async def test_trend_without_dates_is_the_current_school_week(
    monkeypatch, time_zone, week
):
    monkeypatch.setenv("SCHOOL_TIMEZONE", time_zone)
    assert await trend() == week


@pytest.mark.asyncio
async def test_trend_dates():
    dates = {"dateFrom": "2025-11-01", "dateTo": "2025-11-30"}
    assert await trend(**dates) == ("2025-11-01", "2025-11-30")
    with pytest.raises(HTTPException, match="both dateFrom and dateTo"):
        await trend(dateFrom="2025-11-01")
