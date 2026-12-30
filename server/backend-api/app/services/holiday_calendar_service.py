"""
Configurable external holiday calendar provider service.

Uses the public Nager.Date API (https://date.nager.at) via async httpx so
teachers/institutions can preview public holidays for an explicit country,
optional subdivision region, academic year, and timezone before persisting
them into the `holidays` collection.

Provider failures raise `HolidayProviderError` and never mutate stored data.
"""

from __future__ import annotations

import datetime
from typing import Any, Iterable, Mapping, Optional
from zoneinfo import ZoneInfo

import httpx

PROVIDER_NAME = "nager_date"
NAGER_BASE_URL = "https://date.nager.at/api/v3/PublicHolidays"
DEFAULT_TIMEOUT_SECONDS = 10.0


class HolidayProviderError(RuntimeError):
    """Raised when the external holiday calendar provider cannot be queried."""


def resolve_academic_years(academic_year: str) -> list[int]:
    """Return calendar years to fetch for 'YYYY' or consecutive 'YYYY-YYYY'."""
    parts = academic_year.strip().split("-")
    if len(parts) == 1 and parts[0].isdigit() and len(parts[0]) == 4:
        return [int(parts[0])]
    if (
        len(parts) == 2
        and parts[0].isdigit()
        and parts[1].isdigit()
        and len(parts[0]) == 4
        and len(parts[1]) == 4
    ):
        start_year, end_year = int(parts[0]), int(parts[1])
        if end_year != start_year + 1:
            raise ValueError("academic_year range must span consecutive years")
        return [start_year, end_year]
    raise ValueError(
        "academic_year must be 'YYYY' or consecutive 'YYYY-YYYY' (e.g. '2026-2027')"
    )


def normalize_provider_date(raw_value: Any, tz_name: str = "UTC") -> datetime.date:
    """Normalize a provider date or ISO datetime into a local calendar date.

    - Plain ISO dates ('YYYY-MM-DD') are preserved verbatim so timezone shifts
      never move a calendar date backward/forward.
    - Timestamped ISO strings (e.g. '2026-01-25T23:30:00Z') are converted to
      the configured institution timezone before extracting the date.
    """
    if isinstance(raw_value, datetime.datetime):
        tz = ZoneInfo(tz_name)
        dt = (
            raw_value
            if raw_value.tzinfo
            else raw_value.replace(tzinfo=datetime.timezone.utc)
        )
        return dt.astimezone(tz).date()
    if isinstance(raw_value, datetime.date):
        return raw_value

    text = str(raw_value or "").strip()
    if not text:
        raise HolidayProviderError("Holiday provider returned an empty date value.")

    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            return datetime.date.fromisoformat(text)
        except ValueError as exc:
            raise HolidayProviderError(f"Invalid holiday date '{text}'.") from exc

    iso_text = text.replace("Z", "+00:00")
    try:
        parsed = datetime.datetime.fromisoformat(iso_text)
    except ValueError as exc:
        raise HolidayProviderError(f"Invalid holiday date '{text}'.") from exc

    tz = ZoneInfo(tz_name)
    if parsed.tzinfo is None:
        return parsed.date()
    return parsed.astimezone(tz).date()


def _matches_region(entry: Mapping[str, Any], region: Optional[str]) -> bool:
    """Return True if a provider entry applies nationally or to the given region.

    When no subdivision `region` is specified, only nationwide holidays (where
    `counties` is null/empty) are included so unrelated state/regional holidays
    are not selected by default.
    """
    counties = entry.get("counties")
    if not counties:
        # National / nationwide holiday applies regardless of region selection.
        return True
    if not region:
        return False
    target = region.strip().upper()
    return any(str(c).strip().upper() == target for c in counties)


def parse_provider_holidays(
    raw_items: Iterable[Mapping[str, Any]],
    *,
    country_code: str,
    region: Optional[str],
    academic_year: str,
    tz_name: str = "UTC",
) -> list[dict[str, Any]]:
    """Normalize raw Nager.Date JSON items into deterministic candidate dicts."""
    effective_region = (region or country_code).strip().upper()
    parsed: list[dict[str, Any]] = []

    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        if not _matches_region(item, region):
            continue

        raw_name = str(item.get("name") or item.get("localName") or "").strip()
        if not raw_name:
            continue
        name = raw_name[:100]

        date_obj = normalize_provider_date(item.get("date"), tz_name)
        parsed.append(
            {
                "date": date_obj,
                "name": name,
                "source": "imported",
                "provider": PROVIDER_NAME,
                "region": effective_region,
                "academic_year": academic_year,
            }
        )

    parsed.sort(key=lambda h: (h["date"].isoformat(), h["name"].lower()))
    return parsed


def build_holiday_preview(
    candidates: Iterable[Mapping[str, Any]],
    existing_holidays: Iterable[Mapping[str, Any]],
    *,
    country_code: str,
    region: Optional[str],
    academic_year: str,
    tz_name: str = "UTC",
) -> dict[str, Any]:
    """Deduplicate candidates and classify against existing persisted holidays.

    Rules:
    - Duplicate dates inside the provider payload are marked `duplicate_provider`
      (keeping the first deterministic occurrence as the primary candidate).
    - Existing holidays with `source == "manual"` (or missing source, treated
      as manual for legacy records) are marked `override_conflict` so manual
      entries are never silently overwritten.
    - Existing imported holidays on the same date are marked `duplicate_existing`.
    """
    existing_by_date: dict[str, Mapping[str, Any]] = {}
    for doc in existing_holidays:
        date_val = doc.get("date")
        if isinstance(date_val, datetime.date):
            key = date_val.isoformat()
        else:
            key = str(date_val or "").strip()[:10]
        if key:
            existing_by_date[key] = doc

    seen_provider_dates: set[str] = set()
    preview_items: list[dict[str, Any]] = []
    new_count = 0
    duplicate_count = 0
    conflict_count = 0

    for item in candidates:
        date_obj: datetime.date = item["date"]
        date_key = date_obj.isoformat()
        existing = existing_by_date.get(date_key)

        if date_key in seen_provider_dates:
            status = "duplicate_provider"
            duplicate_count += 1
            existing_name = existing.get("name") if existing else None
        else:
            seen_provider_dates.add(date_key)
            if existing is not None:
                existing_source = str(existing.get("source") or "manual").lower()
                existing_name = existing.get("name")
                if existing_source == "manual":
                    status = "override_conflict"
                    conflict_count += 1
                else:
                    status = "duplicate_existing"
                    duplicate_count += 1
            else:
                status = "new"
                existing_name = None
                new_count += 1

        preview_items.append(
            {
                "date": date_obj,
                "name": item["name"],
                "source": item.get("source", "imported"),
                "provider": item.get("provider", PROVIDER_NAME),
                "region": item.get("region", (region or country_code).upper()),
                "academic_year": item.get("academic_year", academic_year),
                "status": status,
                "existing_name": existing_name,
            }
        )

    return {
        "provider": PROVIDER_NAME,
        "country_code": country_code.strip().upper(),
        "region": region.strip().upper() if region else None,
        "academic_year": academic_year.strip(),
        "timezone": tz_name.strip(),
        "candidates": preview_items,
        "new_count": new_count,
        "duplicate_count": duplicate_count,
        "conflict_count": conflict_count,
    }


async def fetch_public_holidays(
    *,
    country_code: str,
    academic_year: str,
    region: Optional[str] = None,
    tz_name: str = "UTC",
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> list[dict[str, Any]]:
    """Fetch and normalize public holidays from Nager.Date for all configured years."""
    normalized_country = country_code.strip().upper()
    years = resolve_academic_years(academic_year)
    all_raw: list[Mapping[str, Any]] = []

    try:
        async with httpx.AsyncClient(timeout=timeout, transport=transport) as client:
            for year in years:
                url = f"{NAGER_BASE_URL}/{year}/{normalized_country}"
                response = await client.get(url)
                if response.status_code == 404:
                    raise HolidayProviderError(
                        f"Country code '{normalized_country}' is not supported "
                        "by holiday provider."
                    )
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, list):
                    raise HolidayProviderError(
                        "Holiday provider returned an unexpected response format."
                    )
                all_raw.extend(payload)
    except HolidayProviderError:
        raise
    except httpx.TimeoutException as exc:
        raise HolidayProviderError(
            "Holiday calendar provider timed out. Existing holidays were not changed."
        ) from exc
    except httpx.HTTPStatusError as exc:
        raise HolidayProviderError(
            f"Holiday calendar provider returned HTTP {exc.response.status_code}."
        ) from exc
    except httpx.RequestError as exc:
        raise HolidayProviderError(
            "Could not reach holiday calendar provider. "
            "Existing holidays were not changed."
        ) from exc
    except ValueError as exc:
        raise HolidayProviderError(
            "Holiday calendar provider returned invalid JSON."
        ) from exc

    return parse_provider_holidays(
        all_raw,
        country_code=normalized_country,
        region=region,
        academic_year=academic_year,
        tz_name=tz_name,
    )
