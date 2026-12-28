"""
Analytics API routes for attendance data.
"""

import asyncio
from datetime import date, datetime, timedelta
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Query

from app.core.security import get_current_user
from app.db.mongo import db
from app.schemas.analytics import SubjectStatsResponse, StudentStat
from app.utils.school_time import school_today

router = APIRouter(prefix="/analytics", tags=["Analytics"])


# -------------------------------------------------------------------------
# HELPER FUNCTIONS (From Branch 304 - Security & Auth)
# -------------------------------------------------------------------------
def _get_teacher_oid(current_user: dict) -> ObjectId:
    if current_user.get("role") != "teacher":
        raise HTTPException(
            status_code=403, detail="Only teachers can access analytics"
        )

    try:
        return ObjectId(current_user["id"])
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid user ID")


async def _get_teacher_subjects(teacher_oid: ObjectId) -> list[dict]:
    subjects_cursor = db.subjects.find(
        {"professor_ids": teacher_oid},
        {"_id": 1, "name": 1, "code": 1},
    )
    return await subjects_cursor.to_list(length=1000)


async def _verify_teacher_class_access(
    teacher_oid: ObjectId, class_oid: ObjectId
) -> None:
    subject = await db.subjects.find_one(
        {"_id": class_oid, "professor_ids": teacher_oid},
        {"_id": 1},
    )
    if not subject:
        raise HTTPException(
            status_code=403,
            detail="You do not have access to this class",
        )


# -------------------------------------------------------------------------
# ENDPOINTS
# -------------------------------------------------------------------------


async def _get_attendance_totals(
    db, subject_ids, start_date: date, end_date: date
) -> dict:
    totals = {"present": 0, "absent": 0, "late": 0, "total": 0}
    if not subject_ids or end_date < start_date:
        return totals
    date_strs = [
        (start_date + timedelta(days=offset)).isoformat()
        for offset in range((end_date - start_date).days + 1)
    ]
    pipeline = [
        {"$match": {"subjectId": {"$in": subject_ids}}},
        {
            "$project": {
                "daily_entries": {
                    "$cond": [
                        {"$eq": [{"$type": "$daily"}, "object"]},
                        {"$objectToArray": "$daily"},
                        [],
                    ]
                }
            }
        },
        {"$unwind": "$daily_entries"},
        {"$match": {"daily_entries.k": {"$in": date_strs}}},
        {
            "$group": {
                "_id": None,
                "present": {
                    "$sum": {
                        "$cond": [
                            {"$isNumber": "$daily_entries.v.present"},
                            "$daily_entries.v.present",
                            0,
                        ]
                    }
                },
                "absent": {
                    "$sum": {
                        "$cond": [
                            {"$isNumber": "$daily_entries.v.absent"},
                            "$daily_entries.v.absent",
                            0,
                        ]
                    }
                },
                "late": {
                    "$sum": {
                        "$cond": [
                            {"$isNumber": "$daily_entries.v.late"},
                            "$daily_entries.v.late",
                            0,
                        ]
                    }
                },
                "total": {
                    "$sum": {
                        "$cond": [
                            {"$isNumber": "$daily_entries.v.total"},
                            "$daily_entries.v.total",
                            0,
                        ]
                    }
                },
            }
        },
    ]
    result = await db.attendance_daily.aggregate(pipeline).to_list(length=1)
    if not result or not isinstance(result[0], dict):
        return totals
    return {key: result[0].get(key) or 0 for key in totals}


def _attendance_trend(current: dict, previous: dict) -> dict:
    previous_total = previous.get("total") or 0
    current_total = current.get("total") or 0
    if previous_total <= 0 or current_total <= 0:
        return {"trend": "unknown", "increase": None, "trendChange": None}
    current_rate = (
        (current.get("present") or 0) / current_total * 100 if current_total > 0 else 0
    )
    previous_rate = (previous.get("present") or 0) / previous_total * 100
    trend_change = round(current_rate - previous_rate, 2)
    trend = "up" if trend_change > 0 else "down" if trend_change < 0 else "neutral"
    return {"trend": trend, "increase": trend_change > 0, "trendChange": trend_change}


@router.get("/dashboard-stats")
async def get_dashboard_stats(
    current_user: dict = Depends(get_current_user),
):
    """
    Get aggregated statistics for Today.
    If today's data is empty, fallback to This Week.
    """
    # Verify teacher
    if current_user["role"] != "teacher":
        raise HTTPException(
            status_code=403, detail="Only teachers can access dashboard stats"
        )

    teacher_oid = ObjectId(current_user["id"])
    subjects = await _get_teacher_subjects(teacher_oid)

    if not subjects:
        return {
            "timeframe": "today",
            "attendanceRate": 0,
            "absent": 0,
            "late": 0,
            "trend": "unknown",
            "increase": None,
            "trendChange": None,
        }

    subject_ids = [s["_id"] for s in subjects]

    today = school_today()
    yesterday = today - timedelta(days=1)
    start_of_week = today - timedelta(days=today.weekday())
    elapsed_week_days = (today - start_of_week).days
    previous_week_start = start_of_week - timedelta(days=7)
    previous_week_end = previous_week_start + timedelta(days=elapsed_week_days)

    (
        today_totals,
        yesterday_totals,
        week_totals,
        previous_week_totals,
    ) = await asyncio.gather(
        _get_attendance_totals(db, subject_ids, today, today),
        _get_attendance_totals(db, subject_ids, yesterday, yesterday),
        _get_attendance_totals(db, subject_ids, start_of_week, today),
        _get_attendance_totals(db, subject_ids, previous_week_start, previous_week_end),
    )

    if today_totals["total"] > 0:
        return {
            "timeframe": "today",
            "attendanceRate": round(
                today_totals["present"] / today_totals["total"] * 100
            ),
            "absent": today_totals["absent"],
            "late": today_totals["late"],
            **_attendance_trend(today_totals, yesterday_totals),
        }

    if week_totals["total"] > 0:
        return {
            "timeframe": "week",
            "attendanceRate": round(
                week_totals["present"] / week_totals["total"] * 100
            ),
            "absent": week_totals["absent"],
            "late": week_totals["late"],
            **_attendance_trend(week_totals, previous_week_totals),
        }

    # No data for today or the current week either
    return {
        "timeframe": "today",
        "attendanceRate": 0,
        "absent": 0,
        "late": 0,
        **_attendance_trend(today_totals, yesterday_totals),
    }


@router.get("/subject/{subject_id}")
async def get_subject_analytics(
    subject_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    Get detailed analytics for a specific subject (context-aware leaderboards).
    """
    # Verify teacher
    if current_user["role"] != "teacher":
        raise HTTPException(
            status_code=403, detail="Only teachers can access subject analytics"
        )

    try:
        subject_oid = ObjectId(subject_id)
        teacher_oid = ObjectId(current_user["id"])
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid ID format")

    # Fetch Subject
    subject = await db.subjects.find_one({"_id": subject_oid})
    if not subject:
        raise HTTPException(status_code=404, detail="Subject not found")

    # Verify Ownership
    if teacher_oid not in subject.get("professor_ids", []):
        raise HTTPException(
            status_code=403, detail="Not authorized to view this subject"
        )

    # Process Student Stats
    students_info = subject.get("students", [])
    if not students_info:
        return SubjectStatsResponse(
            attendance=0.0,
            avgLate=0,
            riskCount=0,
            lateTime="09:00 AM",
            bestPerforming=[],
            needsSupport=[],
        )

    # Fetch Student Names
    student_uids = [s["student_id"] for s in students_info if "student_id" in s]
    users_cursor = db.users.find({"_id": {"$in": student_uids}}, {"_id": 1, "name": 1})
    users_list = []
    async for u in users_cursor:
        users_list.append(u)

    users_map = {str(u["_id"]): u.get("name", "Unknown") for u in users_list}

    stats_list = []
    total_percentage = 0.0
    valid_students_count = 0
    risk_count = 0

    for s in students_info:
        sid_str = str(s.get("student_id"))
        attendance = s.get("attendance", {})
        present = attendance.get("present", 0)
        absent = attendance.get("absent", 0)
        total = present + absent

        if total == 0:
            percentage = 0.0
        else:
            percentage = (present / total) * 100.0

        current_student_stat = StudentStat(
            id=sid_str,
            name=users_map.get(sid_str, "Unknown"),
            score=round(percentage, 1),
        )
        stats_list.append(current_student_stat)

        if total > 0:
            total_percentage += percentage
            valid_students_count += 1

        if percentage < 75.0:
            risk_count += 1

    # Calculate Class Average
    if valid_students_count > 0:
        class_average = round(total_percentage / valid_students_count, 1)
    else:
        class_average = 0.0

    # Sort for Leaderboards
    # Best: High score desc
    best_performing = sorted(stats_list, key=lambda x: x.score, reverse=True)[:5]

    # Needs Support: Low score asc
    needs_support = sorted(stats_list, key=lambda x: x.score)[:5]

    # Calculate Subject Totals for Pie Chart
    # We iterate over students_info again or stats_list?
    # Actually request says "Subject Specific Stats (Pie Chart) GET /analytics/subject/{subject_id}"  # noqa: E501
    # The existing response model SubjectStatsResponse doesn't seem to have totals.
    # I should add totals to the response.
    # But for now, I'll calculate totals from students_info.
    subj_present = sum(s.get("attendance", {}).get("present", 0) for s in students_info)
    subj_absent = sum(s.get("attendance", {}).get("absent", 0) for s in students_info)
    subj_late = sum(s.get("attendance", {}).get("late", 0) for s in students_info)

    return {
        "attendance": class_average,
        "avgLate": 0,
        "riskCount": risk_count,
        "lateTime": "09:00 AM",
        "bestPerforming": best_performing,
        "needsSupport": needs_support,
        "totalPresent": subj_present,
        "totalAbsent": subj_absent,
        "totalLate": subj_late,
    }


@router.get("/attendance-trend")
async def get_attendance_trend(
    classId: Optional[str] = Query(None, description="Class/Subject ID (Optional)"),
    dateFrom: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    dateTo: Optional[str] = Query(None, description="End date (YYYY-MM-DD)"),
    current_user: dict = Depends(get_current_user),
):
    """
    Get attendance trend within a date range.
    Without dates, this is the current week (Monday to Sunday) at the school.
    If classId provided, returns trend for that class.
    If no classId, returns aggregated trend across all teacher's classes.
    """
    # 1. Auth & Get Subjects
    teacher_oid = _get_teacher_oid(current_user)

    if dateFrom is None and dateTo is None:
        today = school_today()
        monday = today - timedelta(days=today.weekday())
        dateFrom = monday.isoformat()
        dateTo = (monday + timedelta(days=6)).isoformat()
    elif dateFrom is None or dateTo is None:
        raise HTTPException(
            status_code=400, detail="Give both dateFrom and dateTo, or neither"
        )

    # Validate dates
    try:
        start_date = datetime.fromisoformat(dateFrom)
        end_date = datetime.fromisoformat(dateTo)
    except ValueError:
        raise HTTPException(
            status_code=400, detail="Invalid date format. Use YYYY-MM-DD"
        )

    if start_date > end_date:
        raise HTTPException(status_code=400, detail="dateFrom must be before dateTo")

    subjects = await _get_teacher_subjects(teacher_oid)
    subject_ids = [s["_id"] for s in subjects]

    if classId:
        try:
            class_oid = ObjectId(classId)
            if class_oid not in subject_ids:
                raise HTTPException(
                    status_code=403, detail="You do not have access to this class"
                )
        except Exception as e:
            if isinstance(e, HTTPException):
                raise e
            raise HTTPException(status_code=400, detail="Invalid classId format")

    if not subject_ids:
        return {
            "classId": classId,
            "dateFrom": dateFrom,
            "dateTo": dateTo,
            "data": [],
        }

    match_filter = {"subjectId": {"$in": subject_ids}}

    if classId:
        # class_oid is already validated to be in subject_ids above
        class_oid = ObjectId(classId)
        match_filter["subjectId"] = class_oid

    # Aggregate by date
    pipeline = [
        {"$match": match_filter},
        {"$project": {"dailyArray": {"$objectToArray": "$daily"}}},
        {"$unwind": "$dailyArray"},
        {"$addFields": {"dateStr": "$dailyArray.k", "stats": "$dailyArray.v"}},
        # Filter by date range (string comparison works for ISO dates YYYY-MM-DD)
        {"$match": {"dateStr": {"$gte": dateFrom, "$lte": dateTo}}},
        {
            "$group": {
                "_id": "$dateStr",
                "present": {"$sum": "$stats.present"},
                "absent": {"$sum": "$stats.absent"},
                "late": {"$sum": "$stats.late"},
                "total": {"$sum": "$stats.total"},
            }
        },
        {"$sort": {"_id": 1}},
    ]

    results = await db.attendance_daily.aggregate(pipeline).to_list(length=1000)

    trend_data = []
    for r in results:
        total = r["total"]
        percentage = (r["present"] / total * 100) if total > 0 else 0.0
        trend_data.append(
            {
                "date": r["_id"],
                "present": r["present"],
                "absent": r["absent"],
                "late": r["late"],
                "total": total,
                "percentage": round(percentage, 1),
            }
        )

    return {
        "classId": classId,
        "dateFrom": dateFrom,
        "dateTo": dateTo,
        "data": trend_data,
    }


@router.get("/monthly-summary")
async def get_monthly_summary(
    classId: Optional[str] = Query(
        None, description="Optional class/subject ID filter"
    ),
    current_user: dict = Depends(get_current_user),
):
    """
    Get monthly attendance summary aggregated by month.
    Can be filtered by classId or return all classes.
    """
    # 1. Auth & Get Subjects (from 304)
    teacher_oid = _get_teacher_oid(current_user)
    subjects = await _get_teacher_subjects(teacher_oid)
    subject_ids = [subject["_id"] for subject in subjects]

    if not subject_ids:
        return {"data": []}

    # Build match filter
    # Use 'subjectId' for DB match (from main schema), but check auth using 304 logic
    match_filter = {"subjectId": {"$in": subject_ids}}

    if classId:
        try:
            class_oid = ObjectId(classId)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid classId format")

        # Verify explicit access if specific class requested (from 304)
        await _verify_teacher_class_access(teacher_oid, class_oid)
        match_filter["subjectId"] = class_oid

    # 2. Aggregate Pipeline (from main - handles 'daily' map unwinding)
    pipeline = [
        {"$match": match_filter},
        # Ensure only documents with 'daily' field are processed
        {"$match": {"daily": {"$exists": True}}},
        # Convert daily map to array of k,v
        {
            "$project": {
                "classId": "$subjectId",
                "dailyArray": {"$objectToArray": "$daily"},
            }
        },
        {"$unwind": "$dailyArray"},
        {
            "$addFields": {
                "date": "$dailyArray.k",
                "summary": "$dailyArray.v",
                "yearMonth": {"$substr": ["$dailyArray.k", 0, 7]},  # Extract YYYY-MM
            }
        },
        {
            "$group": {
                "_id": {
                    "classId": "$classId",
                    "yearMonth": "$yearMonth",
                },
                "totalPresent": {"$sum": "$summary.present"},
                "totalAbsent": {"$sum": "$summary.absent"},
                "totalLate": {"$sum": "$summary.late"},
                "totalStudents": {"$sum": "$summary.total"},
                "daysRecorded": {"$sum": 1},
            }
        },
        {
            "$addFields": {
                "averagePercentage": {
                    "$cond": {
                        "if": {"$gt": ["$totalStudents", 0]},
                        "then": {
                            "$round": [
                                {
                                    "$multiply": [
                                        {
                                            "$divide": [
                                                "$totalPresent",
                                                "$totalStudents",
                                            ]
                                        },
                                        100,
                                    ]
                                },
                                2,
                            ]
                        },
                        "else": 0,
                    }
                }
            }
        },
        {"$sort": {"_id.yearMonth": -1}},
    ]

    results = await db.attendance_daily.aggregate(pipeline).to_list(length=1000)

    # Format response
    summary_data = []
    for result in results:
        summary_data.append(
            {
                "classId": str(result["_id"]["classId"]),
                "month": result["_id"]["yearMonth"],
                "totalPresent": result["totalPresent"],
                "totalAbsent": result["totalAbsent"],
                "totalLate": result["totalLate"],
                "totalStudents": result["totalStudents"],
                "daysRecorded": result["daysRecorded"],
                "averagePercentage": result["averagePercentage"],
            }
        )

    return {"data": summary_data}


@router.get("/class-risk")
async def get_class_risk(
    current_user: dict = Depends(get_current_user),
):
    """
    Get classes at risk (attendance percentage < 75%).
    Returns classes with low attendance rates that need attention.
    """
    # 1. Auth & Scope (from 304)
    teacher_oid = _get_teacher_oid(current_user)
    subjects = await _get_teacher_subjects(teacher_oid)
    subject_ids = [subject["_id"] for subject in subjects]

    if not subject_ids:
        return {"data": []}

    # 2. Pipeline (from main - 'subjectId' match + 'daily' map unwinding)
    pipeline = [
        {"$match": {"subjectId": {"$in": subject_ids}}},
        # Convert daily map to array
        {
            "$project": {
                "classId": "$subjectId",
                "dailyArray": {"$objectToArray": "$daily"},
            }
        },
        {"$unwind": "$dailyArray"},
        {
            "$addFields": {
                "recordDate": "$dailyArray.k",
                "summary": "$dailyArray.v",
            }
        },
        {
            "$group": {
                "_id": "$classId",
                "totalPresent": {"$sum": "$summary.present"},
                "totalAbsent": {"$sum": "$summary.absent"},
                "totalLate": {"$sum": "$summary.late"},
                "totalStudents": {"$sum": "$summary.total"},
                "lastRecorded": {"$max": "$recordDate"},
            }
        },
        {
            "$addFields": {
                "attendancePercentage": {
                    "$cond": {
                        "if": {"$gt": ["$totalStudents", 0]},
                        "then": {
                            "$round": [
                                {
                                    "$multiply": [
                                        {
                                            "$divide": [
                                                "$totalPresent",
                                                "$totalStudents",
                                            ]
                                        },
                                        100,
                                    ]
                                },
                                2,
                            ]
                        },
                        "else": 0,
                    }
                }
            }
        },
        {"$match": {"attendancePercentage": {"$lt": 75}}},
        {"$sort": {"attendancePercentage": 1}},
    ]

    results = await db.attendance_daily.aggregate(pipeline).to_list(length=1000)

    # Get class names from subjects collection
    class_ids = [result["_id"] for result in results]
    subjects_cursor = db.subjects.find(
        {"_id": {"$in": class_ids}}, {"name": 1, "code": 1}
    )
    subjects_list = await subjects_cursor.to_list(length=1000)
    subject_map = {str(s["_id"]): s for s in subjects_list}

    # Format response
    at_risk_classes = []
    for result in results:
        class_id_str = str(result["_id"])
        subject = subject_map.get(class_id_str, {})

        at_risk_classes.append(
            {
                "classId": class_id_str,
                "className": subject.get("name", "Unknown"),
                "classCode": subject.get("code", "N/A"),
                "attendancePercentage": result["attendancePercentage"],
                "totalPresent": result["totalPresent"],
                "totalAbsent": result["totalAbsent"],
                "totalLate": result["totalLate"],
                "totalStudents": result["totalStudents"],
                "lastRecorded": result["lastRecorded"],
            }
        )

    return {"data": at_risk_classes}


@router.get("/global")
async def get_global_stats(
    current_user: dict = Depends(get_current_user),
):
    """
    Get aggregated statistics for the logged-in teacher.
    """
    teacher_oid = _get_teacher_oid(current_user)
    subjects = await _get_teacher_subjects(teacher_oid)

    if not subjects:
        return {
            "attendance": 0.0,
            "riskCount": 0,
            "topSubjects": [],
            "avgLate": 0.0,
            "lateTime": "09:00 AM",
            "totalPresent": 0,
            "totalAbsent": 0,
            "totalLate": 0,
        }

    subject_ids = [s["_id"] for s in subjects]
    subject_map = {str(s["_id"]): s for s in subjects}

    # Aggregate attendance data for all teacher's subjects
    pipeline = [
        {"$match": {"subjectId": {"$in": subject_ids}}},
        # Convert daily map to array
        {
            "$project": {
                "classId": "$subjectId",
                "dailyArray": {"$objectToArray": "$daily"},
            }
        },
        {"$unwind": "$dailyArray"},
        {
            "$addFields": {
                "summary": "$dailyArray.v",
            }
        },
        {
            "$group": {
                "_id": "$classId",
                "totalPresent": {"$sum": "$summary.present"},
                "totalAbsent": {"$sum": "$summary.absent"},
                "totalLate": {"$sum": "$summary.late"},
                "totalStudents": {"$sum": "$summary.total"},
            }
        },
        {
            "$addFields": {
                "attendancePercentage": {
                    "$cond": {
                        "if": {"$gt": ["$totalStudents", 0]},
                        "then": {
                            "$round": [
                                {
                                    "$multiply": [
                                        {
                                            "$divide": [
                                                "$totalPresent",
                                                "$totalStudents",
                                            ]
                                        },
                                        100,
                                    ]
                                },
                                2,
                            ]
                        },
                        "else": 0,
                    }
                }
            }
        },
        {"$sort": {"attendancePercentage": -1}},
    ]

    results = await db.attendance_daily.aggregate(pipeline).to_list(length=1000)

    # Build stats for subjects with attendance data
    subject_stats = []
    # stats_by_id = {} # Unused variable removed
    total_percentage = 0.0
    risk_count = 0

    for result in results:
        class_id_str = str(result["_id"])
        subject_info = subject_map.get(class_id_str, {})
        attendance_pct = result["attendancePercentage"]
        stat = {
            "subjectId": class_id_str,
            "subjectName": subject_info.get("name", "Unknown"),
            "subjectCode": subject_info.get("code", "N/A"),
            "attendancePercentage": attendance_pct,
            "totalPresent": result["totalPresent"],
            "totalAbsent": result["totalAbsent"],
            "totalLate": result["totalLate"],
            "totalStudents": result["totalStudents"],
        }
        subject_stats.append(stat)
        # stats_by_id[class_id_str] = stat
        total_percentage += attendance_pct
        if attendance_pct < 75:
            risk_count += 1

    # Re-sort by attendancePercentage descending
    subject_stats.sort(key=lambda x: x["attendancePercentage"], reverse=True)

    # Recompute overall_attendance
    overall_attendance = (
        round(total_percentage / len(subject_stats), 2) if subject_stats else 0.0
    )

    # Calculate avgLate, totalPresent, totalAbsent across all subjects
    total_present = 0
    total_absent = 0
    total_late = 0

    for s in subject_stats:
        total_present += s.get("totalPresent", 0)
        total_absent += s.get("totalAbsent", 0)
        total_late += s.get("totalLate", 0)

    avg_late = round(total_late / len(subject_stats), 1) if subject_stats else 0.0

    return {
        "attendance": overall_attendance,
        "riskCount": risk_count,
        "avgLate": avg_late,
        "lateTime": "09:00 AM",
        "totalPresent": total_present,
        "totalAbsent": total_absent,
        "totalLate": total_late,
        "topSubjects": subject_stats,
    }


@router.get("/top-performers")
async def get_top_performers(
    current_user: dict = Depends(get_current_user),
):
    """
    Get top performing classes based on attendance percentage.
    """
    # 1. Auth & Get Subjects (from 304)
    teacher_oid = _get_teacher_oid(current_user)
    subjects = await _get_teacher_subjects(teacher_oid)

    if not subjects:
        return {"data": []}

    subject_ids = [s["_id"] for s in subjects]
    subject_map = {str(s["_id"]): s for s in subjects}

    # Aggregate attendance data
    pipeline = [
        {"$match": {"subjectId": {"$in": subject_ids}}},
        {
            "$project": {
                "classId": "$subjectId",
                "dailyArray": {"$objectToArray": "$daily"},
            }
        },
        {"$unwind": "$dailyArray"},
        {
            "$addFields": {
                "summary": "$dailyArray.v",
            }
        },
        {
            "$group": {
                "_id": "$classId",
                "totalPresent": {"$sum": "$summary.present"},
                "totalAbsent": {"$sum": "$summary.absent"},
                "totalLate": {"$sum": "$summary.late"},
                "totalStudents": {"$sum": "$summary.total"},
            }
        },
        {
            "$addFields": {
                "attendancePercentage": {
                    "$cond": {
                        "if": {"$gt": ["$totalStudents", 0]},
                        "then": {
                            "$round": [
                                {
                                    "$multiply": [
                                        {
                                            "$divide": [
                                                "$totalPresent",
                                                "$totalStudents",
                                            ]
                                        },
                                        100,
                                    ]
                                },
                                2,
                            ]
                        },
                        "else": 0,
                    }
                }
            }
        },
        {"$sort": {"attendancePercentage": -1}},
        {"$limit": 5},
    ]

    results = await db.attendance_daily.aggregate(pipeline).to_list(length=5)

    top_performers = []
    for result in results:
        class_id_str = str(result["_id"])
        subject_info = subject_map.get(class_id_str, {})
        top_performers.append(
            {
                "id": class_id_str,
                "name": subject_info.get("name", "Unknown"),
                "score": result["attendancePercentage"],
            }
        )

    return {"data": top_performers}
