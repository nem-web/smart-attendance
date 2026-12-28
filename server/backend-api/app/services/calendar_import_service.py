"""Parse, validate, and normalize timetable, holiday, and exam-day imports."""

from __future__ import annotations

import csv
import io
import re
from datetime import date, time
from typing import Any, Literal

from openpyxl import load_workbook
from pypdf import PdfReader

from app.services.schedule_service import CANONICAL_DAYS

MAX_FILE_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_ROWS = 500
MAX_PDF_PAGES = 20

ALLOWED_EXTENSIONS = {".csv", ".xlsx", ".pdf"}
TIME_PATTERN = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$", re.ASCII)

RecordKind = Literal["timetable", "holiday", "exam"]

DAY_ALIASES = {d.lower(): d for d in CANONICAL_DAYS}
DAY_ALIASES.update(
    {
        "mon": "Monday",
        "tue": "Tuesday",
        "tues": "Tuesday",
        "wed": "Wednesday",
        "thu": "Thursday",
        "thur": "Thursday",
        "thurs": "Thursday",
        "fri": "Friday",
        "sat": "Saturday",
        "sun": "Sunday",
    }
)


class ImportValidationError(ValueError):
    """Raised when an uploaded document is unsupported, oversized, or malformed."""


def _clean(value: Any) -> str:
    if isinstance(value, time):
        return value.strftime("%H:%M")
    return str(value).strip() if value is not None else ""


def _normalize_day(raw: str) -> str | None:
    return DAY_ALIASES.get(raw.strip().lower())


def _parse_iso_date(raw: str) -> str | None:
    text = raw.strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def _parse_csv_rows(content: bytes) -> list[dict[str, str]]:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ImportValidationError("CSV file must be valid UTF-8.") from exc

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ImportValidationError("CSV file is missing a header row.")

    rows: list[dict[str, str]] = []
    for row in reader:
        if len(rows) >= MAX_ROWS:
            raise ImportValidationError(
                f"Import exceeds maximum limit of {MAX_ROWS} rows."
            )
        normalized = {
            _clean(k).lower(): _clean(v) for k, v in row.items() if k is not None
        }
        if any(normalized.values()):
            rows.append(normalized)
    return rows


def _parse_xlsx_rows(content: bytes) -> list[dict[str, str]]:
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:
        raise ImportValidationError("Malformed or unreadable XLSX file.") from exc

    try:
        sheet = wb.active
        if sheet is None:
            raise ImportValidationError("XLSX workbook has no active sheet.")

        row_iter = sheet.iter_rows(values_only=True)
        header_row = next(row_iter, None)
        if not header_row:
            raise ImportValidationError("XLSX sheet is empty.")

        headers = [_clean(cell).lower() for cell in header_row]
        if not any(headers):
            raise ImportValidationError("XLSX sheet is missing a header row.")

        rows: list[dict[str, str]] = []
        for raw_row in row_iter:
            if len(rows) >= MAX_ROWS:
                raise ImportValidationError(
                    f"Import exceeds maximum limit of {MAX_ROWS} rows."
                )
            entry = {
                headers[i]: _clean(raw_row[i] if i < len(raw_row) else "")
                for i in range(len(headers))
                if headers[i]
            }
            if any(entry.values()):
                rows.append(entry)
        return rows
    finally:
        wb.close()


def _parse_pdf_rows(content: bytes) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    try:
        reader = PdfReader(io.BytesIO(content))
        if len(reader.pages) > MAX_PDF_PAGES:
            raise ImportValidationError(
                f"PDF exceeds maximum limit of {MAX_PDF_PAGES} pages."
            )

        for page in reader.pages:
            text = page.extract_text() or ""
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                parts = [p.strip() for p in line.split("|")]
                kind = parts[0].lower() if parts else ""
                if len(parts) < 3 and kind not in ("timetable", "holiday", "exam"):
                    continue
                if kind in ("type", "record_type"):
                    continue
                if len(rows) >= MAX_ROWS:
                    raise ImportValidationError(
                        f"Import exceeds maximum limit of {MAX_ROWS} rows."
                    )

                if kind == "timetable":
                    rows.append(
                        {
                            "type": "timetable",
                            "day": parts[1] if len(parts) > 1 else "",
                            "start_time": parts[2] if len(parts) > 2 else "",
                            "end_time": parts[3] if len(parts) > 3 else "",
                            "subject": parts[4] if len(parts) > 4 else "",
                            "room": parts[5] if len(parts) > 5 else "",
                            "subject_id": parts[6] if len(parts) > 6 else "",
                        }
                    )
                elif kind in ("holiday", "exam"):
                    rows.append(
                        {
                            "type": kind,
                            "date": parts[1] if len(parts) > 1 else "",
                            "name": parts[2] if len(parts) > 2 else "",
                        }
                    )
                else:
                    rows.append({"type": kind, "raw": line})
    except ImportValidationError:
        raise
    except Exception as exc:
        raise ImportValidationError("Malformed or unreadable PDF file.") from exc
    return rows


def extract_rows(filename: str, content: bytes) -> list[dict[str, str]]:
    """Validate file size/extension and extract normalized string row dicts."""
    if not content:
        raise ImportValidationError("Uploaded file is empty.")
    if len(content) > MAX_FILE_BYTES:
        raise ImportValidationError(
            "File exceeds maximum allowed size of "
            f"{MAX_FILE_BYTES // (1024 * 1024)} MB."
        )

    lower_name = (filename or "").lower()
    ext = "." + lower_name.rsplit(".", 1)[-1] if "." in lower_name else ""
    if ext not in ALLOWED_EXTENSIONS:
        raise ImportValidationError(
            "Unsupported file type. Allowed: .csv, .xlsx, .pdf."
        )

    if ext == ".csv":
        return _parse_csv_rows(content)
    if ext == ".xlsx":
        return _parse_xlsx_rows(content)
    return _parse_pdf_rows(content)


def build_preview(
    rows: list[dict[str, str]],
    existing_holidays: set[str] | None = None,
    existing_exams: set[str] | None = None,
    existing_slots: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate extracted rows and return categorized preview + errors/conflicts."""
    existing_holidays = existing_holidays or set()
    existing_exams = existing_exams or set()

    timetable: list[dict[str, Any]] = []
    holidays: list[dict[str, Any]] = []
    exams: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    seen_holidays: set[str] = set()
    seen_exams: set[str] = set()
    seen_intervals: list[tuple[str, str, str]] = []
    for es in existing_slots or []:
        ed = _normalize_day(str(es.get("day", "")))
        est = str(es.get("start_time", "")).strip()
        eet = str(es.get("end_time", "")).strip()
        if ed and TIME_PATTERN.fullmatch(est) and TIME_PATTERN.fullmatch(eet):
            seen_intervals.append((ed, est, eet))

    for idx, row in enumerate(rows, start=1):
        kind = (row.get("type") or row.get("record_type") or "").strip().lower()
        row_errors: list[str] = []

        if kind == "timetable":
            day = _normalize_day(row.get("day", ""))
            start_time = row.get("start_time", "").strip()
            end_time = row.get("end_time", "").strip()
            subject = row.get("subject", "").strip()
            subject_id = row.get("subject_id", "").strip()
            room = row.get("room", "").strip() or None

            if not day:
                row_errors.append(f"Invalid day '{row.get('day', '')}'.")
            if not TIME_PATTERN.fullmatch(start_time):
                row_errors.append(f"Invalid start_time '{start_time}' (use HH:MM).")
            if not TIME_PATTERN.fullmatch(end_time):
                row_errors.append(f"Invalid end_time '{end_time}' (use HH:MM).")
            if (
                TIME_PATTERN.fullmatch(start_time)
                and TIME_PATTERN.fullmatch(end_time)
                and end_time <= start_time
            ):
                row_errors.append("end_time must be after start_time.")
            if not subject_id:
                row_errors.append("Missing subject_id (required before confirmation).")

            if not row_errors and day:
                for sd, sst, set_ in seen_intervals:
                    if sd == day and start_time < set_ and sst < end_time:
                        row_errors.append(
                            f"Timetable slot {day} {start_time}-{end_time} "
                            f"overlaps with {sst}-{set_}."
                        )
                        break

            if row_errors:
                errors.append({"row": idx, "type": "timetable", "errors": row_errors})
            else:
                seen_intervals.append((day, start_time, end_time))
                timetable.append(
                    {
                        "row": idx,
                        "day": day,
                        "start_time": start_time,
                        "end_time": end_time,
                        "subject": subject or None,
                        "subject_id": subject_id or None,
                        "room": room,
                    }
                )

        elif kind in ("holiday", "exam"):
            iso_date = _parse_iso_date(row.get("date", ""))
            name = row.get("name", "").strip()

            if not iso_date:
                row_errors.append(
                    f"Invalid date '{row.get('date', '')}' (use YYYY-MM-DD)."
                )
            if not name:
                row_errors.append("Missing name.")

            if iso_date:
                if kind == "holiday":
                    if iso_date in seen_holidays:
                        row_errors.append(f"Duplicate holiday date {iso_date} in file.")
                    if iso_date in existing_holidays:
                        row_errors.append(f"Holiday already exists on {iso_date}.")
                else:
                    if iso_date in seen_exams:
                        row_errors.append(f"Duplicate exam date {iso_date} in file.")
                    if iso_date in existing_exams:
                        row_errors.append(f"Exam already exists on {iso_date}.")

            if row_errors:
                errors.append({"row": idx, "type": kind, "errors": row_errors})
            elif kind == "holiday":
                seen_holidays.add(iso_date)
                holidays.append({"row": idx, "date": iso_date, "name": name})
            else:
                seen_exams.add(iso_date)
                exams.append({"row": idx, "date": iso_date, "name": name})

        else:
            errors.append(
                {
                    "row": idx,
                    "type": kind or "unknown",
                    "errors": [
                        f"Unknown record type '{kind}'. "
                        "Expected timetable, holiday, or exam."
                    ],
                }
            )

    all_holiday_dates = existing_holidays | seen_holidays
    all_exam_dates = existing_exams | seen_exams
    for overlap in sorted(all_holiday_dates & all_exam_dates):
        if overlap in seen_holidays or overlap in seen_exams:
            errors.append(
                {
                    "row": None,
                    "type": "overlap",
                    "errors": [
                        f"Date {overlap} overlaps between a holiday and an exam day."
                    ],
                }
            )

    return {
        "timetable": timetable,
        "holidays": holidays,
        "exams": exams,
        "errors": errors,
        "summary": {
            "timetable_count": len(timetable),
            "holiday_count": len(holidays),
            "exam_count": len(exams),
            "error_count": len(errors),
            "can_confirm": len(errors) == 0
            and (len(timetable) + len(holidays) + len(exams)) > 0,
        },
    }
