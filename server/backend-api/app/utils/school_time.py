"""The current time where the school is, not where the server runs."""

import os
from datetime import date, datetime

import pytz

DEFAULT_TIMEZONE = "Asia/Kolkata"


def school_now() -> datetime:
    """Return the current time in ``SCHOOL_TIMEZONE``."""
    try:
        school_tz = pytz.timezone(os.getenv("SCHOOL_TIMEZONE", DEFAULT_TIMEZONE))
    except pytz.UnknownTimeZoneError:
        school_tz = pytz.timezone(DEFAULT_TIMEZONE)
    return datetime.now(school_tz)


def school_today() -> date:
    """Return today's date at the school. Attendance is stored under this date."""
    return school_now().date()
