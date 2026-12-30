"""
Pydantic schemas for Holiday management.
Used by the holidays API routes for request/response validation.

Holidays are stored in a dedicated `holidays` collection (per issue #315),
decoupled from the teacher document.
"""

from pydantic import BaseModel, Field, field_validator
from typing import List, Literal, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import datetime
import re


class HolidayCreate(BaseModel):
    """Schema for creating a new holiday."""

    date: datetime.date = Field(..., description="The date of the holiday (YYYY-MM-DD)")
    name: str = Field(
        ...,
        min_length=1,
        max_length=100,
        description="Name of the holiday, e.g. 'Diwali'",
    )


class HolidayResponse(BaseModel):
    """Schema for a holiday returned from the API."""

    id: str = Field(..., description="Unique identifier for the holiday")
    date: datetime.date = Field(..., description="The date of the holiday (YYYY-MM-DD)")
    name: str = Field(..., description="Name of the holiday")
    source: str = Field(
        default="manual",
        description="Provenance source: 'manual' or 'imported'",
    )
    provider: Optional[str] = Field(
        default=None,
        description="External provider identifier if imported, e.g. 'nager_date'",
    )
    region: Optional[str] = Field(
        default=None,
        description="Country or subdivision code used when importing",
    )
    academic_year: Optional[str] = Field(
        default=None,
        description="Academic year label, e.g. '2026' or '2026-2027'",
    )


class HolidayListResponse(BaseModel):
    """Schema for the list of holidays returned from the API."""

    holidays: List[HolidayResponse] = Field(default_factory=list)


class MessageResponse(BaseModel):
    """Generic message response."""

    message: str


ACADEMIC_YEAR_RE = re.compile(r"^(\d{4})(?:-(\d{4}))?$")
COUNTRY_CODE_RE = re.compile(r"^[A-Z]{2}$")
SUBDIVISION_RE = re.compile(r"^[A-Z]{2}-[A-Z0-9]{1,3}$")


def _validate_country_code(value: str) -> str:
    code = value.strip().upper()
    if not COUNTRY_CODE_RE.match(code):
        raise ValueError("country_code must be a 2-letter ISO code (e.g. 'IN', 'US')")
    return code


def _validate_region(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip().upper()
    if not cleaned:
        return None
    if not SUBDIVISION_RE.match(cleaned):
        raise ValueError(
            "region must be an ISO subdivision code like 'IN-MH' or 'US-CA'"
        )
    return cleaned


def _validate_academic_year(value: str) -> str:
    cleaned = value.strip()
    match = ACADEMIC_YEAR_RE.match(cleaned)
    if not match:
        raise ValueError(
            "academic_year must be 'YYYY' or consecutive 'YYYY-YYYY' (e.g. '2026-2027')"
        )
    start_year = int(match.group(1))
    end_year_str = match.group(2)
    if end_year_str is not None:
        end_year = int(end_year_str)
        if end_year != start_year + 1:
            raise ValueError("academic_year range must span consecutive years")
    return cleaned


def _validate_timezone(value: str) -> str:
    cleaned = value.strip()
    try:
        ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Invalid IANA timezone: '{cleaned}'") from exc
    return cleaned


class HolidayCalendarConfigBase(BaseModel):
    """Configurable, opt-in holiday calendar settings for a teacher/institution."""

    country_code: str = Field(..., description="2-letter ISO country code, e.g. 'US'")
    region: Optional[str] = Field(
        default=None,
        description="Optional ISO subdivision code, e.g. 'US-CA'",
    )
    academic_year: str = Field(
        ...,
        description="Academic year ('YYYY' or 'YYYY-YYYY', e.g. '2026-2027')",
    )
    timezone: str = Field(
        default="UTC",
        description="IANA timezone for date boundary normalization",
    )
    enabled: bool = Field(
        default=False,
        description="Whether automatic holiday calendar integration is opted in",
    )

    @field_validator("country_code")
    @classmethod
    def check_country_code(cls, v: str) -> str:
        return _validate_country_code(v)

    @field_validator("region")
    @classmethod
    def check_region(cls, v: Optional[str]) -> Optional[str]:
        return _validate_region(v)

    @field_validator("academic_year")
    @classmethod
    def check_academic_year(cls, v: str) -> str:
        return _validate_academic_year(v)

    @field_validator("timezone")
    @classmethod
    def check_timezone(cls, v: str) -> str:
        return _validate_timezone(v)


class HolidayCalendarConfigRequest(HolidayCalendarConfigBase):
    """Request payload for saving or previewing holiday calendar configuration."""


class HolidayCalendarConfigResponse(HolidayCalendarConfigBase):
    """Persisted holiday calendar configuration returned from the API."""

    provider: str = Field(default="nager_date")
    configured: bool = Field(default=True)


CandidateStatus = Literal[
    "new",
    "duplicate_existing",
    "duplicate_provider",
    "override_conflict",
]


class HolidayCandidateItem(BaseModel):
    """A single candidate holiday returned during calendar preview."""

    date: datetime.date
    name: str = Field(..., min_length=1, max_length=100)
    source: str = Field(default="imported")
    provider: str = Field(default="nager_date")
    region: str = Field(..., description="Effective country or subdivision code")
    academic_year: str
    status: CandidateStatus
    existing_name: Optional[str] = None


class HolidayCalendarPreviewResponse(BaseModel):
    """Preview result before any imported holiday is persisted."""

    provider: str = Field(default="nager_date")
    country_code: str
    region: Optional[str] = None
    academic_year: str
    timezone: str
    candidates: List[HolidayCandidateItem] = Field(default_factory=list)
    new_count: int = 0
    duplicate_count: int = 0
    conflict_count: int = 0


class HolidayImportSelection(BaseModel):
    """A teacher-approved candidate holiday to persist."""

    date: datetime.date
    name: str = Field(..., min_length=1, max_length=100)
    overwrite: bool = Field(
        default=False,
        description="Explicit per-date approval to replace an existing holiday",
    )
    expected_existing_name: Optional[str] = Field(
        default=None,
        description=(
            "Existing holiday name reviewed during preview; "
            "prevents replacing changed entries"
        ),
    )


class HolidayCalendarImportRequest(BaseModel):
    """Request payload to persist reviewed holiday candidates."""

    country_code: str
    region: Optional[str] = None
    academic_year: str
    timezone: str = "UTC"
    provider: str = "nager_date"
    holidays: List[HolidayImportSelection] = Field(default_factory=list)

    @field_validator("country_code")
    @classmethod
    def check_country_code(cls, v: str) -> str:
        return _validate_country_code(v)

    @field_validator("region")
    @classmethod
    def check_region(cls, v: Optional[str]) -> Optional[str]:
        return _validate_region(v)

    @field_validator("academic_year")
    @classmethod
    def check_academic_year(cls, v: str) -> str:
        return _validate_academic_year(v)

    @field_validator("timezone")
    @classmethod
    def check_timezone(cls, v: str) -> str:
        return _validate_timezone(v)


class HolidayCalendarImportResponse(BaseModel):
    """Summary of persisted imported holidays."""

    imported_count: int
    skipped_count: int
    overwritten_count: int
    holidays: List[HolidayResponse] = Field(default_factory=list)
