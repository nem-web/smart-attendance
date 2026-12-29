"""Unit and regression tests for configurable automatic holiday calendars (issue #587)."""

from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from pydantic import ValidationError

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.schemas.holiday import (
    HolidayCalendarConfigRequest,
    HolidayCalendarImportRequest,
    HolidayImportSelection,
)
from app.services.holiday_calendar_service import (
    HolidayProviderError,
    build_holiday_preview,
    fetch_public_holidays,
    normalize_provider_date,
    parse_provider_holidays,
    resolve_academic_years,
)


def test_resolve_academic_years_single_and_span():
    assert resolve_academic_years("2026") == [2026]
    assert resolve_academic_years("2026-2027") == [2026, 2027]
    with pytest.raises(ValueError, match="consecutive"):
        resolve_academic_years("2026-2028")
    with pytest.raises(ValueError):
        resolve_academic_years("26")


def test_schema_validation_rejects_invalid_config():
    cfg = HolidayCalendarConfigRequest(
        country_code="in",
        region="in-mh",
        academic_year="2026-2027",
        timezone="Asia/Kolkata",
        enabled=True,
    )
    assert cfg.country_code == "IN"
    assert cfg.region == "IN-MH"

    with pytest.raises(ValidationError):
        HolidayCalendarConfigRequest(
            country_code="IND",
            academic_year="2026",
            timezone="UTC",
        )
    with pytest.raises(ValidationError):
        HolidayCalendarConfigRequest(
            country_code="US",
            academic_year="2026-2029",
            timezone="UTC",
        )
    with pytest.raises(ValidationError):
        HolidayCalendarConfigRequest(
            country_code="US",
            academic_year="2026",
            timezone="Mars/Phobos",
        )


def test_normalize_provider_date_respects_timezone_boundaries():
    # Plain ISO dates stay unchanged regardless of timezone
    assert normalize_provider_date("2026-01-26", "Asia/Kolkata") == datetime.date(2026, 1, 26)
    assert normalize_provider_date("2026-01-26", "America/New_York") == datetime.date(2026, 1, 26)

    # UTC timestamp near midnight shifts according to institution timezone
    assert normalize_provider_date("2026-01-25T23:30:00Z", "Asia/Kolkata") == datetime.date(2026, 1, 26)
    assert normalize_provider_date("2026-01-26T02:00:00Z", "America/New_York") == datetime.date(2026, 1, 25)


def test_parse_provider_holidays_filters_by_region():
    raw = [
        {"date": "2026-01-01", "name": "New Year's Day", "counties": None},
        {"date": "2026-03-31", "name": "Cesar Chavez Day", "counties": ["US-CA"]},
        {"date": "2026-04-20", "name": "Patriots' Day", "counties": ["US-MA"]},
    ]
    parsed = parse_provider_holidays(
        raw,
        country_code="US",
        region="US-CA",
        academic_year="2026",
        tz_name="America/Los_Angeles",
    )
    assert [h["name"] for h in parsed] == ["New Year's Day", "Cesar Chavez Day"]
    assert all(h["provider"] == "nager_date" for h in parsed)
    assert all(h["region"] == "US-CA" for h in parsed)


def test_build_holiday_preview_deduplicates_and_flags_manual_overrides():
    candidates = [
        {"date": datetime.date(2026, 1, 1), "name": "New Year's Day", "region": "US"},
        {"date": datetime.date(2026, 1, 1), "name": "New Year Duplicate", "region": "US"},
        {"date": datetime.date(2026, 1, 26), "name": "Founders Day", "region": "US"},
        {"date": datetime.date(2026, 7, 4), "name": "Independence Day", "region": "US"},
    ]
    existing = [
        {"date": "2026-01-26", "name": "Custom Teacher Holiday", "source": "manual"},
        {"date": "2026-07-04", "name": "Independence Day", "source": "imported"},
    ]
    preview = build_holiday_preview(
        candidates,
        existing,
        country_code="US",
        region=None,
        academic_year="2026",
        tz_name="UTC",
    )
    statuses = [(c["date"].isoformat(), c["status"]) for c in preview["candidates"]]
    assert statuses == [
        ("2026-01-01", "new"),
        ("2026-01-01", "duplicate_provider"),
        ("2026-01-26", "override_conflict"),
        ("2026-07-04", "duplicate_existing"),
    ]
    assert preview["new_count"] == 1
    assert preview["duplicate_count"] == 2
    assert preview["conflict_count"] == 1


@pytest.mark.asyncio
async def test_fetch_public_holidays_success_multi_year():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/2026/US"):
            return httpx.Response(
                200,
                json=[{"date": "2026-12-25", "name": "Christmas Day", "counties": None}],
            )
        if request.url.path.endswith("/2027/US"):
            return httpx.Response(
                200,
                json=[{"date": "2027-01-01", "name": "New Year's Day", "counties": None}],
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    items = await fetch_public_holidays(
        country_code="US",
        academic_year="2026-2027",
        tz_name="UTC",
        transport=transport,
    )
    assert [(i["date"].isoformat(), i["name"]) for i in items] == [
        ("2026-12-25", "Christmas Day"),
        ("2027-01-01", "New Year's Day"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status_code,body,expected_msg",
    [
        (404, {"title": "Not Found"}, "not supported"),
        (500, {"error": "boom"}, "HTTP 500"),
        (200, {"not": "a list"}, "unexpected response"),
    ],
)
async def test_fetch_public_holidays_handles_provider_failures(
    status_code: int, body: dict, expected_msg: str
):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, content=json.dumps(body))

    with pytest.raises(HolidayProviderError, match=expected_msg):
        await fetch_public_holidays(
            country_code="ZZ",
            academic_year="2026",
            transport=httpx.MockTransport(handler),
        )


@pytest.mark.asyncio
async def test_fetch_public_holidays_handles_timeout():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(HolidayProviderError, match="timed out"):
        await fetch_public_holidays(
            country_code="US",
            academic_year="2026",
            transport=httpx.MockTransport(handler),
        )


@pytest.mark.asyncio
async def test_import_route_skips_manual_override_by_default_and_overwrites_on_opt_in():
    import app.api.routes.holidays as holidays_route

    teacher_oid = "teacher-1"
    existing_docs = [
        {"_id": "id-1", "teacher_id": teacher_oid, "date": "2026-01-26", "name": "Manual Day", "source": "manual"}
    ]

    class FakeCursor:
        async def to_list(self, length=None):
            return list(existing_docs)

    fake_holidays = MagicMock()
    fake_holidays.find.return_value = FakeCursor()
    fake_holidays.insert_one = AsyncMock(return_value=SimpleNamespace(inserted_id="id-2"))
    fake_holidays.update_one = AsyncMock()
    fake_db = SimpleNamespace(holidays=fake_holidays)

    payload = HolidayCalendarImportRequest(
        country_code="IN",
        academic_year="2026",
        timezone="Asia/Kolkata",
        overwrite_existing=False,
        holidays=[
            HolidayImportSelection(date=datetime.date(2026, 1, 26), name="Republic Day"),
            HolidayImportSelection(date=datetime.date(2026, 8, 15), name="Independence Day"),
            HolidayImportSelection(date=datetime.date(2026, 8, 15), name="Duplicate Independence Day"),
        ],
    )
    current = {"teacher": {"_id": teacher_oid}}

    with patch.object(holidays_route, "db", fake_db):
        res = await holidays_route.import_calendar_holidays(payload, current=current)

    assert res.imported_count == 1
    assert res.skipped_count == 2
    assert res.overwritten_count == 0
    fake_holidays.update_one.assert_not_awaited()

    payload_overwrite = payload.model_copy(update={"overwrite_existing": True})
    with patch.object(holidays_route, "db", fake_db):
        res2 = await holidays_route.import_calendar_holidays(payload_overwrite, current=current)

    assert res2.imported_count == 1
    assert res2.overwritten_count == 1
    assert res2.skipped_count == 1
    fake_holidays.update_one.assert_awaited_once()
