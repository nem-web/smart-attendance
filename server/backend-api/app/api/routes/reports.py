"""
Reports Export Routes - PDF & CSV Export for Attendance Reports
"""

import html
import io
import csv
import re
import logging
from datetime import date, datetime
from typing import Optional

from fastapi import APIRouter, HTTPException, Depends, Query
from fastapi.responses import StreamingResponse
from bson import ObjectId
from bson.errors import InvalidId
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.platypus import (
    SimpleDocTemplate,
    Table,
    TableStyle,
    Paragraph,
    Spacer,
    PageBreak,
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER

from app.db.mongo import db
from app.api.deps import get_current_teacher
from app.services.attendance_daily import apply_date_range

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/reports", tags=["Reports"])

# Default attendance threshold percentage for "Good" status
DEFAULT_ATTENDANCE_THRESHOLD = 75


def _safe_filename(name: str) -> str:
    """Sanitize a string for use in a Content-Disposition filename.

    Strips non-alphanumeric characters (except underscores and hyphens),
    collapses duplicate underscores, and limits length.
    """
    sanitized = re.sub(r"[^\w\-]", "_", name)
    sanitized = re.sub(r"_+", "_", sanitized).strip("_")
    return sanitized[:100] or "subject"


def _sanitize_csv_value(value: str) -> str:
    """Prevent CSV injection by prefixing dangerous characters with a single quote.

    Spreadsheet applications may interpret cells starting with =, +, -, or @
    as formulas. Prefixing with a single quote neutralises this.
    """
    if isinstance(value, str) and value and value[0] in ("=", "+", "-", "@"):
        return f"'{value}"
    return value


def _calculate_attendance_stats(
    present: int, absent: int, threshold: int = DEFAULT_ATTENDANCE_THRESHOLD
) -> tuple[int, float, str, str]:
    """Calculate attendance statistics and determine status.

    Args:
        present: Number of classes attended
        absent: Number of classes missed
        threshold: Percentage threshold for "Good" status

    Returns:
        tuple: (total, percentage, status, color)
            - total: Total number of classes
            - percentage: Attendance percentage
            - status: Status label ("Good", "Warning", or "At Risk")
            - color: Color for status display ("green", "orange", or "red")
    """
    total = present + absent
    percentage = 0 if total == 0 else round((present / total) * 100, 1)

    if percentage >= threshold:
        status = "Good"
        color = "green"
    elif percentage >= threshold - 10:
        status = "Warning"
        color = "orange"
    else:
        status = "At Risk"
        color = "red"

    return total, percentage, status, color


async def _get_subject_and_validate(subject_id: str, current_teacher: dict):
    """Fetch subject from DB and verify the teacher has access.

    Returns:
        tuple: (subject_doc, teacher_id)

    Raises:
        HTTPException: On invalid ID, missing subject, or access denial.
    """
    try:
        oid = ObjectId(subject_id)
    except (InvalidId, Exception):
        raise HTTPException(status_code=400, detail="Invalid subject ID format")

    subject = await db.subjects.find_one({"_id": oid})

    # Fallback: try "classes" collection if "subjects" returned nothing
    if not subject:
        subject = await db.classes.find_one({"_id": oid})

    if not subject:
        raise HTTPException(status_code=404, detail="Subject not found")

    teacher_id = current_teacher["id"]
    professor_ids = [str(pid) for pid in subject.get("professor_ids", [])]

    # Also check "teacher_id" field in case the schema uses that instead
    subject_teacher = str(subject.get("teacher_id", ""))

    if str(teacher_id) not in professor_ids and str(teacher_id) != subject_teacher:
        raise HTTPException(status_code=403, detail="Access denied for this subject")

    return subject, teacher_id


def _check_date_range(start_date: Optional[date], end_date: Optional[date]):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(
            status_code=400, detail="end_date must be on or after start_date"
        )


def _missing_days_note(days: int) -> str:
    return (
        f"Not included: {days} day(s) in this range have no record of who was present."
    )


def _add_page_footer(canvas, doc, school_name):
    """Draw page number, timestamp, and confidentiality note on every page."""
    canvas.saveState()
    canvas.setFont("Helvetica", 9)
    canvas.setFillColor(colors.gray)

    # Page number on the right
    page_num = canvas.getPageNumber()
    canvas.drawRightString(doc.pagesize[0] - 30, 30, f"Page {page_num}")

    # School name + confidential on the left
    canvas.drawString(30, 30, f"{school_name} - Confidential")

    # Generated timestamp in the center
    canvas.setFont("Helvetica", 7)
    timestamp = f"Generated on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
    canvas.drawCentredString(doc.pagesize[0] / 2, 30, timestamp)

    canvas.restoreState()


def _resolve_student_roll(student_profile: dict) -> str:
    roll = student_profile.get("roll")

    if roll in (None, ""):
        roll = student_profile.get("roll_number")

    if roll in (None, ""):
        return "N/A"

    return str(roll)


@router.get("/preview")
async def preview_report(
    subject_id: str = Query(..., description="Subject ID"),
    start_date: Optional[date] = Query(None, description="Start date (YYYY-MM-DD)"),
    end_date: Optional[date] = Query(
        None, description="Last date, included (YYYY-MM-DD)"
    ),
    current_teacher: dict = Depends(get_current_teacher),
):
    """Return the verified students and the counters that the exports contain."""
    _check_date_range(start_date, end_date)
    subject, _ = await _get_subject_and_validate(subject_id, current_teacher)
    missing_days = await apply_date_range(subject, start_date, end_date, database=db)

    verified = [s for s in subject.get("students", []) if s.get("verified", False)]
    ids = [s["student_id"] for s in verified]
    profiles = {
        s["userId"]: s async for s in db.students.find({"userId": {"$in": ids}})
    }
    users = {u["_id"]: u async for u in db.users.find({"_id": {"$in": ids}})}

    return {
        "students": [
            {
                "student_id": str(s["student_id"]),
                "name": users.get(s["student_id"], {}).get("name", "Unknown"),
                "roll": _resolve_student_roll(profiles.get(s["student_id"], {})),
                "present": s.get("attendance", {}).get("present", 0),
                "absent": s.get("attendance", {}).get("absent", 0),
            }
            for s in verified
        ],
        "days_without_details": missing_days,
    }


@router.get("/export/pdf")
async def export_attendance_pdf(
    subject_id: str = Query(..., description="Subject ID"),
    start_date: Optional[date] = Query(None, description="Start date (YYYY-MM-DD)"),
    end_date: Optional[date] = Query(
        None, description="Last date, included (YYYY-MM-DD)"
    ),
    current_teacher: dict = Depends(get_current_teacher),
):
    """Export attendance report as a professional PDF document.

    Generates aggregated statistics for verified students.
    """
    _check_date_range(start_date, end_date)
    try:
        # --- Validate subject & teacher access ---
        subject, teacher_id = await _get_subject_and_validate(
            subject_id, current_teacher
        )
        missing_days = await apply_date_range(
            subject, start_date, end_date, database=db
        )

        # --- Get teacher name ---
        teacher = await db.users.find_one({"_id": ObjectId(teacher_id)})
        teacher_name = (
            teacher.get("name", "Unknown Teacher") if teacher else "Unknown Teacher"
        )
        school_name = "Smart Attendance System"

        # --- Get students with their attendance data from subject ---
        subject_students = subject.get("students", [])

        # Get student user IDs
        student_user_ids = [s["student_id"] for s in subject_students]

        # Fetch student profiles and users
        students_cursor = db.students.find({"userId": {"$in": student_user_ids}})
        users_cursor = db.users.find({"_id": {"$in": student_user_ids}})

        students_map = {str(s["userId"]): s async for s in students_cursor}
        users_map = {str(u["_id"]): u async for u in users_cursor}

        # --- Create PDF buffer ---
        buffer = io.BytesIO()

        # Portrait A4 is sufficient for aggregated data
        doc = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            rightMargin=30,
            leftMargin=30,
            topMargin=50,
            bottomMargin=50,
        )

        elements = []

        # --- Styles ---
        styles = getSampleStyleSheet()

        title_style = ParagraphStyle(
            "CustomTitle",
            parent=styles["Heading1"],
            fontSize=20,
            textColor=colors.HexColor("#1e40af"),
            spaceAfter=20,
            alignment=TA_CENTER,
            fontName="Helvetica-Bold",
        )

        header_style = ParagraphStyle(
            "HeaderStyle",
            parent=styles["Normal"],
            fontSize=10,
            textColor=colors.HexColor("#374151"),
            spaceAfter=6,
            fontName="Helvetica",
        )

        # --- Header Section ---
        elements.append(Paragraph(html.escape(school_name), title_style))
        elements.append(Spacer(1, 10))

        # Report metadata (2-column layout)
        date_range_str = f"{start_date or 'All Time'} to {end_date or 'Present'}"
        safe_teacher = html.escape(teacher_name)
        safe_subject = html.escape(subject.get("name", "Unknown"))
        safe_code = html.escape(subject.get("code", "N/A"))

        metadata_data = [
            [
                Paragraph(f"<b>Teacher:</b> {safe_teacher}", header_style),
                Paragraph(f"<b>Subject:</b> {safe_subject}", header_style),
            ],
            [
                Paragraph(
                    f"<b>Date Range:</b> {html.escape(date_range_str)}",
                    header_style,
                ),
                Paragraph(
                    f"<b>Generated:</b> {datetime.now().strftime('%Y-%m-%d %H:%M')}",
                    header_style,
                ),
            ],
            [
                Paragraph(
                    f"<b>Total Students:</b> "
                    f"{len([s for s in subject_students if s.get('verified', False)])}",
                    header_style,
                ),
                Paragraph(f"<b>Subject Code:</b> {safe_code}", header_style),
            ],
        ]

        metadata_table = Table(metadata_data, colWidths=[doc.width / 2.0] * 2)
        metadata_table.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ]
            )
        )
        elements.append(metadata_table)
        if missing_days:
            elements.append(Paragraph(_missing_days_note(missing_days), header_style))
        elements.append(Spacer(1, 20))

        # --- Attendance Statistics Table ---
        table_data = [
            [
                "Student Name",
                "Roll No",
                "Total Classes",
                "Attended",
                "Percentage",
                "Status",
            ]
        ]

        for s in subject_students:
            # Only include verified students
            if not s.get("verified", False):
                continue

            student_id_str = str(s["student_id"])
            student_profile = students_map.get(student_id_str, {})
            user = users_map.get(student_id_str, {})

            # Get attendance counts and calculate stats
            attendance = s.get("attendance", {})
            present = attendance.get("present", 0)
            absent = attendance.get("absent", 0)

            total, percentage, status, status_color = _calculate_attendance_stats(
                present, absent
            )

            # Get student info
            name = html.escape(user.get("name", "Unknown"))
            roll_no = html.escape(_resolve_student_roll(student_profile))

            table_data.append(
                [
                    name,
                    roll_no,
                    str(total),
                    str(present),
                    f"{percentage}%",
                    Paragraph(
                        f"<font color='{status_color}'>"
                        f"<b>{html.escape(status)}</b></font>",
                        styles["Normal"],
                    ),
                ]
            )

        if len(table_data) > 1:
            # Calculate column widths proportionally
            col_widths = [
                doc.width * 0.30,  # Name
                doc.width * 0.15,  # Roll
                doc.width * 0.15,  # Total
                doc.width * 0.15,  # Attended
                doc.width * 0.12,  # Percentage
                doc.width * 0.13,  # Status
            ]

            attendance_table = Table(table_data, colWidths=col_widths, repeatRows=1)
            attendance_table.setStyle(
                TableStyle(
                    [
                        # Header row
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e40af")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
                        ("ALIGN", (0, 0), (-1, 0), "CENTER"),
                        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTSIZE", (0, 0), (-1, 0), 11),
                        ("BOTTOMPADDING", (0, 0), (-1, 0), 12),
                        ("TOPPADDING", (0, 0), (-1, 0), 10),
                        # Body rows
                        ("BACKGROUND", (0, 1), (-1, -1), colors.white),
                        ("TEXTCOLOR", (0, 1), (-1, -1), colors.black),
                        ("ALIGN", (0, 1), (-1, -1), "CENTER"),
                        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                        ("FONTSIZE", (0, 1), (-1, -1), 10),
                        ("BOTTOMPADDING", (0, 1), (-1, -1), 8),
                        ("TOPPADDING", (0, 1), (-1, -1), 6),
                        # Grid
                        ("GRID", (0, 0), (-1, -1), 1, colors.HexColor("#e5e7eb")),
                        ("LINEBELOW", (0, 0), (-1, 0), 2, colors.HexColor("#1e40af")),
                        # Alternating row backgrounds
                        (
                            "ROWBACKGROUNDS",
                            (0, 1),
                            (-1, -1),
                            [colors.white, colors.HexColor("#f9fafb")],
                        ),
                        # Column alignments
                        ("ALIGN", (0, 1), (0, -1), "LEFT"),  # Name left-aligned
                    ]
                )
            )

            elements.append(attendance_table)
        else:
            no_data_style = ParagraphStyle(
                "NoData",
                parent=styles["Normal"],
                fontSize=12,
                alignment=TA_CENTER,
                textColor=colors.gray,
                spaceBefore=40,
            )
            elements.append(
                Paragraph(
                    "No verified students found for this subject.",
                    no_data_style,
                )
            )

        # --- Build PDF with footer ---
        doc.build(
            elements,
            onFirstPage=lambda c, d: _add_page_footer(c, d, school_name),
            onLaterPages=lambda c, d: _add_page_footer(c, d, school_name),
        )

        buffer.seek(0)

        safe_name = _safe_filename(subject.get("name", "subject"))
        filename = (
            f"attendance_report_{safe_name}_{datetime.now().strftime('%Y%m%d')}.pdf"
        )

        return StreamingResponse(
            buffer,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to generate PDF report")
        raise HTTPException(status_code=500, detail="Failed to generate PDF report")


@router.get("/export/csv")
async def export_attendance_csv(
    subject_id: str = Query(..., description="Subject ID"),
    start_date: Optional[date] = Query(None, description="Start date (YYYY-MM-DD)"),
    end_date: Optional[date] = Query(
        None, description="Last date, included (YYYY-MM-DD)"
    ),
    current_teacher: dict = Depends(get_current_teacher),
):
    """Export attendance report as a CSV file.

    Generates aggregated attendance statistics per student.
    """
    _check_date_range(start_date, end_date)
    try:
        # --- Validate subject & teacher access ---
        subject, teacher_id = await _get_subject_and_validate(
            subject_id, current_teacher
        )
        await apply_date_range(subject, start_date, end_date, database=db)

        # --- Get students with their attendance data from subject ---
        subject_students = subject.get("students", [])

        # Get student user IDs
        student_user_ids = [s["student_id"] for s in subject_students]

        # Fetch student profiles and users
        students_cursor = db.students.find({"userId": {"$in": student_user_ids}})
        users_cursor = db.users.find({"_id": {"$in": student_user_ids}})

        students_map = {str(s["userId"]): s async for s in students_cursor}
        users_map = {str(u["_id"]): u async for u in users_cursor}

        # --- Build CSV in memory ---
        string_buffer = io.StringIO()
        writer = csv.writer(string_buffer)

        # Header row matching what the frontend displays
        writer.writerow(
            [
                "Student Name",
                "Roll No",
                "Total Classes",
                "Attended",
                "Percentage",
                "Status",
            ]
        )

        for s in subject_students:
            # Only include verified students
            if not s.get("verified", False):
                continue

            student_id_str = str(s["student_id"])
            student_profile = students_map.get(student_id_str, {})
            user = users_map.get(student_id_str, {})

            # Get attendance counts and calculate stats
            attendance = s.get("attendance", {})
            present = attendance.get("present", 0)
            absent = attendance.get("absent", 0)

            total, percentage, status, _ = _calculate_attendance_stats(present, absent)

            # Get student info
            name = user.get("name", "Unknown")
            roll_no = _resolve_student_roll(student_profile)

            writer.writerow(
                [
                    _sanitize_csv_value(name),
                    _sanitize_csv_value(str(roll_no)),
                    _sanitize_csv_value(str(total)),
                    _sanitize_csv_value(str(present)),
                    _sanitize_csv_value(f"{percentage}%"),
                    _sanitize_csv_value(status),
                ]
            )

        # Convert to bytes for streaming
        csv_bytes = io.BytesIO(string_buffer.getvalue().encode("utf-8"))
        csv_bytes.seek(0)

        safe_name = _safe_filename(subject.get("name", "subject"))
        filename = (
            f"attendance_report_{safe_name}_{datetime.now().strftime('%Y%m%d')}.csv"
        )

        return StreamingResponse(
            csv_bytes,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to generate CSV report")
        raise HTTPException(status_code=500, detail="Failed to generate CSV report")


@router.get("/export/combined-pdf")
async def export_combined_attendance_pdf(
    start_date: Optional[date] = Query(None, description="Start date (YYYY-MM-DD)"),
    end_date: Optional[date] = Query(
        None, description="Last date, included (YYYY-MM-DD)"
    ),
    current_teacher: dict = Depends(get_current_teacher),
):
    """Export combined attendance report for all subjects as a professional PDF document.

    Generates aggregated statistics for verified students across all subjects managed by the teacher.
    """
    _check_date_range(start_date, end_date)
    try:
        teacher_id = current_teacher["id"]

        # --- Fetch all subjects for the teacher ---
        subjects_cursor = db.subjects.find({"professor_ids": teacher_id})
        subjects = await subjects_cursor.to_list(length=None)

        if not subjects:
            # Fallback: check "teacher_id" field
            subjects_cursor = db.subjects.find({"teacher_id": teacher_id})
            subjects = await subjects_cursor.to_list(length=None)

        if not subjects:
            raise HTTPException(
                status_code=404, detail="No subjects found for this teacher"
            )

        missing_days = {
            subject["_id"]: await apply_date_range(
                subject, start_date, end_date, database=db
            )
            for subject in subjects
        }

        # --- Get teacher name ---
        teacher = await db.users.find_one({"_id": ObjectId(teacher_id)})
        teacher_name = (
            teacher.get("name", "Unknown Teacher") if teacher else "Unknown Teacher"
        )
        school_name = "Smart Attendance System"

        # --- Create PDF buffer ---
        buffer = io.BytesIO()

        # Portrait A4 is sufficient for aggregated data
        doc = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            rightMargin=30,
            leftMargin=30,
            topMargin=50,
            bottomMargin=50,
        )

        elements = []
        styles = getSampleStyleSheet()

        title_style = ParagraphStyle(
            "CustomTitle",
            parent=styles["Heading1"],
            fontSize=20,
            textColor=colors.HexColor("#1e40af"),
            spaceAfter=20,
            alignment=TA_CENTER,
            fontName="Helvetica-Bold",
        )

        header_style = ParagraphStyle(
            "HeaderStyle",
            parent=styles["Normal"],
            fontSize=10,
            textColor=colors.HexColor("#374151"),
            spaceAfter=6,
            fontName="Helvetica",
        )

        # --- Generate Summary Page ---
        summary_data = [["Subject", "Code", "Students", "Avg Attendance"]]
        total_students_set = set()

        for subject in subjects:
            subj_students = subject.get("students", [])
            verified_students = [s for s in subj_students if s.get("verified", False)]
            count = len(verified_students)

            total_attend = 0
            total_classes = 0

            if count > 0:
                for s in verified_students:
                    total_students_set.add(str(s.get("student_id")))
                    att = s.get("attendance", {})
                    p = att.get("present", 0)
                    a = att.get("absent", 0)
                    total_classes += p + a
                    total_attend += p

                avg_pct = (
                    (total_attend / total_classes * 100) if total_classes > 0 else 0
                )
            else:
                avg_pct = 0

            summary_data.append(
                [
                    subject.get("name", "Unknown"),
                    subject.get("code", "N/A"),
                    str(count),
                    f"{avg_pct:.1f}%",
                ]
            )

        # Summary Header
        elements.append(Paragraph("Combined Attendance Report", title_style))
        elements.append(Spacer(1, 10))

        elements.append(
            Paragraph(f"<b>Teacher:</b> {html.escape(teacher_name)}", header_style)
        )
        elements.append(
            Paragraph(f"<b>School:</b> {html.escape(school_name)}", header_style)
        )
        elements.append(
            Paragraph(
                f"<b>Date:</b> {datetime.now().strftime('%Y-%m-%d')}", header_style
            )
        )
        elements.append(
            Paragraph(
                f"<b>Total Unique Students:</b> {len(total_students_set)}", header_style
            )
        )
        elements.append(Spacer(1, 20))

        # Summary Table
        col_widths = [
            doc.width * 0.4,
            doc.width * 0.2,
            doc.width * 0.2,
            doc.width * 0.2,
        ]
        summary_table = Table(summary_data, colWidths=col_widths, repeatRows=1)
        summary_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e40af")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
                    ("ALIGN", (0, 0), (-1, 0), "CENTER"),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("BOTTOMPADDING", (0, 0), (-1, 0), 12),
                    ("GRID", (0, 0), (-1, -1), 1, colors.HexColor("#e5e7eb")),
                    (
                        "ROWBACKGROUNDS",
                        (0, 1),
                        (-1, -1),
                        [colors.white, colors.HexColor("#f9fafb")],
                    ),
                ]
            )
        )
        elements.append(summary_table)
        elements.append(PageBreak())

        # --- Loop through subjects and generate report sections ---
        for index, subject in enumerate(subjects):
            # No PageBreak needed at start because we just added one after summary
            # But we need PageBreak between subjects
            if index > 0:
                elements.append(PageBreak())

            # --- Get students with their attendance data from subject ---
            subject_students = subject.get("students", [])

            # Get student user IDs
            student_user_ids = [s["student_id"] for s in subject_students]

            # Fetch student profiles and users
            if student_user_ids:
                students_cursor = db.students.find(
                    {"userId": {"$in": student_user_ids}}
                )
                users_cursor = db.users.find({"_id": {"$in": student_user_ids}})

                students_map = {str(s["userId"]): s async for s in students_cursor}
                users_map = {str(u["_id"]): u async for u in users_cursor}
            else:
                students_map = {}
                users_map = {}

            # --- Header Section for Subject ---
            elements.append(
                Paragraph(
                    f"{html.escape(subject.get('name', 'Unknown'))} Report", title_style
                )
            )
            elements.append(Spacer(1, 10))

            # Report metadata (2-column layout)
            date_range_str = f"{start_date or 'All Time'} to {end_date or 'Present'}"
            safe_teacher = html.escape(teacher_name)
            safe_subject = html.escape(subject.get("name", "Unknown"))
            safe_code = html.escape(subject.get("code", "N/A"))

            metadata_data = [
                [
                    Paragraph(f"<b>Teacher:</b> {safe_teacher}", header_style),
                    Paragraph(f"<b>Subject:</b> {safe_subject}", header_style),
                ],
                [
                    Paragraph(
                        f"<b>Date Range:</b> {html.escape(date_range_str)}",
                        header_style,
                    ),
                    Paragraph(
                        f"<b>Generated:</b> {datetime.now().strftime('%Y-%m-%d %H:%M')}",
                        header_style,
                    ),
                ],
                [
                    Paragraph(
                        f"<b>Total Students:</b> "
                        f"{len([s for s in subject_students if s.get('verified', False)])}",
                        header_style,
                    ),
                    Paragraph(f"<b>Subject Code:</b> {safe_code}", header_style),
                ],
            ]

            metadata_table = Table(metadata_data, colWidths=[doc.width / 2.0] * 2)
            metadata_table.setStyle(
                TableStyle(
                    [
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 0),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ]
                )
            )
            elements.append(metadata_table)
            if days := missing_days[subject["_id"]]:
                elements.append(Paragraph(_missing_days_note(days), header_style))
            elements.append(Spacer(1, 20))

            # --- Attendance Statistics Table ---
            table_data = [
                [
                    "Student Name",
                    "Roll No",
                    "Total Classes",
                    "Attended",
                    "Percentage",
                    "Status",
                ]
            ]

            for s in subject_students:
                # Only include verified students
                if not s.get("verified", False):
                    continue

                student_id_str = str(s["student_id"])
                student_profile = students_map.get(student_id_str, {})
                user = users_map.get(student_id_str, {})

                # Get attendance counts and calculate stats
                attendance = s.get("attendance", {})
                present = attendance.get("present", 0)
                absent = attendance.get("absent", 0)

                total, percentage, status, status_color = _calculate_attendance_stats(
                    present, absent
                )

                # Get student info
                name = html.escape(user.get("name", "Unknown"))
                roll_no = html.escape(_resolve_student_roll(student_profile))

                table_data.append(
                    [
                        name,
                        roll_no,
                        str(total),
                        str(present),
                        f"{percentage}%",
                        Paragraph(
                            f"<font color='{status_color}'>"
                            f"<b>{html.escape(status)}</b></font>",
                            styles["Normal"],
                        ),
                    ]
                )

            if len(table_data) > 1:
                # Calculate column widths proportionally
                col_widths = [
                    doc.width * 0.30,  # Name
                    doc.width * 0.15,  # Roll
                    doc.width * 0.15,  # Total
                    doc.width * 0.15,  # Attended
                    doc.width * 0.12,  # Percentage
                    doc.width * 0.13,  # Status
                ]

                attendance_table = Table(table_data, colWidths=col_widths, repeatRows=1)
                attendance_table.setStyle(
                    TableStyle(
                        [
                            # Header row
                            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e40af")),
                            ("TEXTCOLOR", (0, 0), (-1, 0), colors.whitesmoke),
                            ("ALIGN", (0, 0), (-1, 0), "CENTER"),
                            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                            ("FONTSIZE", (0, 0), (-1, 0), 11),
                            ("BOTTOMPADDING", (0, 0), (-1, 0), 12),
                            ("TOPPADDING", (0, 0), (-1, 0), 10),
                            # Body rows
                            ("BACKGROUND", (0, 1), (-1, -1), colors.white),
                            ("TEXTCOLOR", (0, 1), (-1, -1), colors.black),
                            ("ALIGN", (0, 1), (-1, -1), "CENTER"),
                            ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                            ("FONTSIZE", (0, 1), (-1, -1), 10),
                            ("BOTTOMPADDING", (0, 1), (-1, -1), 8),
                            ("TOPPADDING", (0, 1), (-1, -1), 6),
                            # Grid
                            ("GRID", (0, 0), (-1, -1), 1, colors.HexColor("#e5e7eb")),
                            (
                                "LINEBELOW",
                                (0, 0),
                                (-1, 0),
                                2,
                                colors.HexColor("#1e40af"),
                            ),
                            # Alternating row backgrounds
                            (
                                "ROWBACKGROUNDS",
                                (0, 1),
                                (-1, -1),
                                [colors.white, colors.HexColor("#f9fafb")],
                            ),
                            # Column alignments
                            ("ALIGN", (0, 1), (0, -1), "LEFT"),  # Name left-aligned
                        ]
                    )
                )

                elements.append(attendance_table)
            else:
                no_data_style = ParagraphStyle(
                    "NoData",
                    parent=styles["Normal"],
                    fontSize=12,
                    alignment=TA_CENTER,
                    textColor=colors.gray,
                    spaceBefore=40,
                )
                elements.append(
                    Paragraph(
                        "No verified students found for this subject.",
                        no_data_style,
                    )
                )

        # --- Build PDF with footer ---
        doc.build(
            elements,
            onFirstPage=lambda c, d: _add_page_footer(c, d, school_name),
            onLaterPages=lambda c, d: _add_page_footer(c, d, school_name),
        )

        buffer.seek(0)

        filename = f"combined_attendance_report_{datetime.now().strftime('%Y%m%d')}.pdf"

        return StreamingResponse(
            buffer,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    except HTTPException:
        raise
    except Exception:
        logger.exception("Failed to generate PDF report")
        raise HTTPException(status_code=500, detail="Failed to generate PDF report")
