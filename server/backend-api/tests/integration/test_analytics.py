"""
Integration tests for analytics endpoints.
"""

import pytest
from httpx import AsyncClient
from bson import ObjectId
from datetime import date, datetime, timedelta

from app.api.routes import analytics


@pytest.mark.asyncio
async def test_attendance_trend(client: AsyncClient, db, teacher_token_header):
    """Test GET /analytics/attendance-trend endpoint"""
    teacher_id = ObjectId()
    headers = teacher_token_header(str(teacher_id))

    # Create a test class
    class_id = ObjectId()
    subject_id = class_id
    await db.subjects.insert_one(
        {
            "_id": class_id,
            "name": "Computer Science",
            "code": "CS101",
            "professor_ids": [teacher_id],
        }
    )

    # Insert test data for different dates
    today = datetime.now().date()
    dates = [
        (today - timedelta(days=2)).isoformat(),
        (today - timedelta(days=1)).isoformat(),
        today.isoformat(),
    ]

    daily_map = {}
    for i, date_str in enumerate(dates):
        daily_map[date_str] = {
            "present": 20 + i,
            "absent": 5 - i,
            "late": 1,
            "total": 26,
            "percentage": round(((20 + i) / 26) * 100, 2),
            "teacherId": ObjectId(),
        }

    await db.attendance_daily.insert_one(
        {
            "classId": class_id,
            "subjectId": subject_id,
            "daily": daily_map,
            "createdAt": datetime.now(),
        }
    )

    # Test the endpoint
    response = await client.get(
        f"/analytics/attendance-trend?classId={str(class_id)}&dateFrom={dates[0]}&dateTo={dates[2]}",
        headers=headers,
    )

    assert response.status_code == 200
    data = response.json()

    assert data["classId"] == str(class_id)
    assert data["dateFrom"] == dates[0]
    assert data["dateTo"] == dates[2]
    assert len(data["data"]) == 3

    # Verify first record
    assert data["data"][0]["date"] == dates[0]
    assert data["data"][0]["present"] == 20
    assert data["data"][0]["absent"] == 5

    # Verify last record
    assert data["data"][2]["date"] == dates[2]
    assert data["data"][2]["present"] == 22
    assert data["data"][2]["absent"] == 3


@pytest.mark.asyncio
async def test_attendance_trend_invalid_dates(
    client: AsyncClient, db, teacher_token_header
):
    """Test attendance trend with invalid date formats"""
    teacher_id = ObjectId()
    headers = teacher_token_header(str(teacher_id))
    class_id = ObjectId()

    # Invalid date format
    response = await client.get(
        f"/analytics/attendance-trend?classId={str(class_id)}&dateFrom=invalid&dateTo=2024-01-01",
        headers=headers,
    )
    assert response.status_code == 400
    assert "Invalid date format" in response.json()["detail"]

    # dateFrom after dateTo
    response = await client.get(
        f"/analytics/attendance-trend?classId={str(class_id)}&dateFrom=2024-12-31&dateTo=2024-01-01",
        headers=headers,
    )
    assert response.status_code == 400
    assert "dateFrom must be before dateTo" in response.json()["detail"]


@pytest.mark.asyncio
async def test_attendance_trend_invalid_class_id(
    client: AsyncClient, db, teacher_token_header
):
    """Test attendance trend with invalid classId"""
    teacher_id = ObjectId()
    # Create a dummy subject so the teacher has subjects and we don't hit the empty subjects check
    await db.subjects.insert_one(
        {
            "name": "Maths",
            "code": "MATH101",
            "professor_ids": [teacher_id],
        }
    )
    headers = teacher_token_header(str(teacher_id))
    response = await client.get(
        "/analytics/attendance-trend?classId=invalid&dateFrom=2024-01-01&dateTo=2024-12-31",
        headers=headers,
    )
    assert response.status_code == 400
    assert "Invalid classId format" in response.json()["detail"]


@pytest.mark.asyncio
async def test_monthly_summary(client: AsyncClient, db, teacher_token_header):
    """Test GET /analytics/monthly-summary endpoint"""
    teacher_id = ObjectId()
    headers = teacher_token_header(str(teacher_id))
    class_id = ObjectId()
    await db.subjects.insert_one(
        {
            "_id": class_id,
            "name": "Computer Science",
            "code": "CS101",
            "professor_ids": [teacher_id],
        }
    )

    # Insert test data for different months
    daily_map = {
        "2024-01-15": {
            "present": 20,
            "absent": 5,
            "late": 1,
            "total": 26,
            "percentage": 76.92,
            "teacherId": ObjectId(),
        },
        "2024-01-20": {
            "present": 22,
            "absent": 4,
            "late": 0,
            "total": 26,
            "percentage": 84.62,
            "teacherId": teacher_id,
        },
        "2024-02-10": {
            "present": 18,
            "absent": 8,
            "late": 0,
            "total": 26,
            "percentage": 69.23,
            "teacherId": teacher_id,
        },
    }

    await db.attendance_daily.insert_one(
        {"classId": class_id, "subjectId": class_id, "daily": daily_map}
    )

    # Test without filter
    response = await client.get("/analytics/monthly-summary", headers=headers)
    assert response.status_code == 200
    data = response.json()
    assert "data" in data
    assert len(data["data"]) >= 2  # At least 2 months

    # Test with classId filter
    response = await client.get(
        f"/analytics/monthly-summary?classId={str(class_id)}",
        headers=headers,
    )
    assert response.status_code == 200
    data = response.json()

    assert len(data["data"]) == 2  # Two months
    # Data is sorted by month descending
    assert data["data"][0]["month"] == "2024-02"
    assert data["data"][0]["totalPresent"] == 18
    assert data["data"][0]["daysRecorded"] == 1

    assert data["data"][1]["month"] == "2024-01"
    assert data["data"][1]["totalPresent"] == 42  # 20 + 22
    assert data["data"][1]["daysRecorded"] == 2


@pytest.mark.asyncio
async def test_monthly_summary_invalid_class_id(
    client: AsyncClient, db, teacher_token_header
):
    """Test monthly summary with invalid classId"""
    teacher_id = ObjectId()
    headers = teacher_token_header(str(teacher_id))

    # Create at least one subject so the endpoint doesn't return early
    await db.subjects.insert_one(
        {
            "name": "Chemistry",
            "code": "CHEM101",
            "professor_ids": [teacher_id],
        }
    )

    response = await client.get(
        "/analytics/monthly-summary?classId=invalid",
        headers=headers,
    )
    assert response.status_code == 400
    assert "Invalid classId" in response.json()["detail"]


@pytest.mark.asyncio
async def test_class_risk(client: AsyncClient, db, teacher_token_header):
    """Test GET /analytics/class-risk endpoint"""
    teacher_id = ObjectId()
    headers = teacher_token_header(str(teacher_id))

    # Create test classes with different attendance rates

    # Class 1: High attendance (>75%)
    class1_id = ObjectId()
    await db.subjects.insert_one(
        {
            "_id": class1_id,
            "name": "Computer Science",
            "code": "CS101",
            "professor_ids": [teacher_id],
        }
    )
    await db.attendance_daily.insert_one(
        {
            "classId": class1_id,
            "subjectId": class1_id,
            "daily": {
                "2024-01-15": {
                    "present": 23,
                    "absent": 3,
                    "late": 0,
                    "total": 26,
                    "percentage": 88.46,
                }
            },
        }
    )

    # Class 2: Low attendance (<75%)
    class2_id = ObjectId()
    await db.subjects.insert_one(
        {
            "_id": class2_id,
            "name": "Mathematics",
            "code": "MATH101",
            "professor_ids": [teacher_id],
        }
    )
    await db.attendance_daily.insert_one(
        {
            "classId": class2_id,
            "subjectId": class2_id,
            "daily": {
                "2024-01-15": {
                    "present": 15,
                    "absent": 11,
                    "late": 0,
                    "total": 26,
                    "percentage": 57.69,
                }
            },
        }
    )

    # Class 3: Low attendance (<75%)
    class3_id = ObjectId()
    await db.subjects.insert_one(
        {
            "_id": class3_id,
            "name": "Physics",
            "code": "PHY101",
            "professor_ids": [teacher_id],
        }
    )
    await db.attendance_daily.insert_one(
        {
            "classId": class3_id,
            "subjectId": class3_id,
            "daily": {
                "2024-01-16": {
                    "present": 18,
                    "absent": 8,
                    "late": 0,
                    "total": 26,
                    "percentage": 69.23,
                }
            },
        }
    )

    # Test the endpoint
    response = await client.get("/analytics/class-risk", headers=headers)
    assert response.status_code == 200
    data = response.json()

    assert "data" in data
    # Should only return classes with <75% attendance
    assert len(data["data"]) == 2

    # Verify classes are sorted by percentage (ascending)
    assert (
        data["data"][0]["attendancePercentage"]
        <= data["data"][1]["attendancePercentage"]
    )

    # Verify the low attendance class is included
    class_ids = [c["classId"] for c in data["data"]]
    assert str(class2_id) in class_ids
    assert str(class3_id) in class_ids
    assert (
        str(class1_id) not in class_ids
    )  # High attendance class should not be included

    # Verify class details
    math_class = next(c for c in data["data"] if c["classId"] == str(class2_id))
    assert math_class["className"] == "Mathematics"
    assert math_class["classCode"] == "MATH101"
    assert math_class["attendancePercentage"] == 57.69
    assert math_class["totalPresent"] == 15
    assert math_class["totalAbsent"] == 11


@pytest.mark.asyncio
async def test_class_risk_empty(client: AsyncClient, db, teacher_token_header):
    """Test class risk when no classes are at risk"""
    teacher_id = ObjectId()
    headers = teacher_token_header(str(teacher_id))

    # Create a class with high attendance
    class_id = ObjectId()
    await db.subjects.insert_one(
        {
            "_id": class_id,
            "name": "Computer Science",
            "code": "CS101",
            "professor_ids": [teacher_id],
        }
    )
    await db.attendance_daily.insert_one(
        {
            "classId": class_id,
            "subjectId": class_id,
            "daily": {
                "2024-01-15": {
                    "present": 24,
                    "absent": 2,
                    "late": 0,
                    "total": 26,
                    "percentage": 92.31,
                }
            },
        }
    )

    # Test the endpoint
    response = await client.get("/analytics/class-risk", headers=headers)
    assert response.status_code == 200
    data = response.json()

    assert "data" in data
    assert len(data["data"]) == 0  # No classes at risk


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/analytics/attendance-trend?classId=507f1f77bcf86cd799439011&dateFrom=2024-01-01&dateTo=2024-01-31",
        "/analytics/monthly-summary",
        "/analytics/class-risk",
    ],
)
async def test_analytics_requires_auth(client: AsyncClient, db, path):
    response = await client.get(path)
    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/analytics/attendance-trend?classId=507f1f77bcf86cd799439011&dateFrom=2024-01-01&dateTo=2024-01-31",
        "/analytics/monthly-summary",
        "/analytics/class-risk",
    ],
)
async def test_analytics_teacher_only(
    client: AsyncClient, db, student_token_header, path
):
    student_id = ObjectId()
    response = await client.get(path, headers=student_token_header(str(student_id)))
    assert response.status_code == 403
    assert "Only teachers" in response.json()["detail"]




@pytest.mark.asyncio
async def test_attendance_trend_forbidden_for_unowned_class(
    client: AsyncClient, db, teacher_token_header
):
    teacher_id = ObjectId()
    headers = teacher_token_header(str(teacher_id))
    other_teacher_id = ObjectId()
    class_id = ObjectId()

    await db.subjects.insert_one(
        {
            "_id": class_id,
            "name": "Mathematics",
            "code": "MATH101",
            "professor_ids": [other_teacher_id],
        }
    )

    response = await client.get(
        f"/analytics/attendance-trend?classId={class_id}&dateFrom=2024-01-01&dateTo=2024-01-31",
        headers=headers,
    )

    assert response.status_code == 403
    assert "access to this class" in response.json()["detail"]


@pytest.mark.asyncio
async def test_monthly_summary_forbidden_for_unowned_class(
    client: AsyncClient, db, teacher_token_header
):
    teacher_id = ObjectId()
    headers = teacher_token_header(str(teacher_id))
    other_teacher_id = ObjectId()
    class_id = ObjectId()

    # Create at least one subject for the teacher so the endpoint doesn't return early
    await db.subjects.insert_one(
        {
            "name": "Chemistry",
            "code": "CHEM101",
            "professor_ids": [teacher_id],
        }
    )

    await db.subjects.insert_one(
        {
            "_id": class_id,
            "name": "Mathematics",
            "code": "MATH101",
            "professor_ids": [other_teacher_id],
        }
    )

    response = await client.get(
        f"/analytics/monthly-summary?classId={class_id}",
        headers=headers,
    )

    assert response.status_code == 403
    assert "access to this class" in response.json()["detail"]


@pytest.mark.asyncio
async def test_monthly_summary_filters_to_teacher_subjects(
    client: AsyncClient, db, teacher_token_header
):
    teacher_id = ObjectId()
    headers = teacher_token_header(str(teacher_id))
    own_subject = ObjectId()
    other_subject = ObjectId()

    await db.subjects.insert_many(
        [
            {
                "_id": own_subject,
                "name": "Owned Subject",
                "code": "OWN101",
                "professor_ids": [teacher_id],
            },
            {
                "_id": other_subject,
                "name": "Other Subject",
                "code": "OTH101",
                "professor_ids": [ObjectId()],
            },
        ]
    )

    await db.attendance_daily.insert_many(
        [
            {
                "classId": own_subject,
                "subjectId": own_subject,
                "daily": {
                    "2024-01-15": {
                        "present": 18,
                        "absent": 8,
                        "late": 0,
                        "total": 26,
                        "percentage": 69.23,
                    }
                },
            },
            {
                "classId": other_subject,
                "subjectId": other_subject,
                "daily": {
                    "2024-01-15": {
                        "present": 5,
                        "absent": 21,
                        "late": 0,
                        "total": 26,
                        "percentage": 19.23,
                    }
                },
            },
        ]
    )

    response = await client.get("/analytics/monthly-summary", headers=headers)
    assert response.status_code == 200
    data = response.json()["data"]

    assert len(data) == 1
    assert data[0]["classId"] == str(own_subject)


@pytest.mark.asyncio
async def test_class_risk_filters_to_teacher_subjects(
    client: AsyncClient, db, teacher_token_header
):
    teacher_id = ObjectId()
    headers = teacher_token_header(str(teacher_id))
    own_subject = ObjectId()
    other_subject = ObjectId()

    await db.subjects.insert_many(
        [
            {
                "_id": own_subject,
                "name": "Owned Subject",
                "code": "OWN101",
                "professor_ids": [teacher_id],
            },
            {
                "_id": other_subject,
                "name": "Other Subject",
                "code": "OTH101",
                "professor_ids": [ObjectId()],
            },
        ]
    )

    await db.attendance_daily.insert_many(
        [
            {
                "classId": own_subject,
                "subjectId": own_subject,
                "daily": {
                    "2024-01-15": {
                        "present": 18,
                        "absent": 8,
                        "late": 0,
                        "total": 26,
                        "percentage": 69.23,
                    }
                },
            },
            {
                "classId": other_subject,
                "subjectId": other_subject,
                "daily": {
                    "2024-01-15": {
                        "present": 3,
                        "absent": 23,
                        "late": 0,
                        "total": 26,
                        "percentage": 11.54,
                    }
                },
            },
        ]
    )

    response = await client.get("/analytics/class-risk", headers=headers)
    assert response.status_code == 200
    data = response.json()["data"]

    assert len(data) == 1
    assert data[0]["classId"] == str(own_subject)


@pytest.mark.asyncio
async def test_global_stats(client: AsyncClient, db, teacher_token_header):
    """Test GET /analytics/global endpoint"""
    # Get teacher ID from the token header
    # For this test, we'll use a mock teacher ID
    teacher_id = ObjectId()

    # Create subjects for the teacher
    subject1_id = ObjectId()
    subject2_id = ObjectId()
    subject3_id = ObjectId()

    await db.subjects.insert_many(
        [
            {
                "_id": subject1_id,
                "name": "Computer Science",
                "code": "CS101",
                "professor_ids": [teacher_id],
            },
            {
                "_id": subject2_id,
                "name": "Mathematics",
                "code": "MATH101",
                "professor_ids": [teacher_id],
            },
            {
                "_id": subject3_id,
                "name": "Physics",
                "code": "PHY101",
                "professor_ids": [teacher_id],
            },
        ]
    )

    # Create attendance records for each subject
    # Subject 1: High attendance (85%)
    await db.attendance_daily.insert_one(
        {
            "classId": subject1_id,
            "subjectId": subject1_id,
            "daily": {
                "2024-01-15": {
                    "present": 22,
                    "absent": 4,
                    "late": 0,
                    "total": 26,
                    "percentage": 84.62,
                    "teacherId": teacher_id,
                },
                "2024-01-16": {
                    "present": 23,
                    "absent": 3,
                    "late": 0,
                    "total": 26,
                    "percentage": 88.46,
                    "teacherId": teacher_id,
                },
            },
        }
    )

    # Subject 2: Medium attendance (70% - at risk)
    await db.attendance_daily.insert_one(
        {
            "classId": subject2_id,
            "subjectId": subject2_id,
            "daily": {
                "2024-01-15": {
                    "present": 18,
                    "absent": 8,
                    "late": 0,
                    "total": 26,
                    "percentage": 69.23,
                    "teacherId": teacher_id,
                }
            },
        }
    )

    # Subject 3: High attendance (90%)
    await db.attendance_daily.insert_one(
        {
            "classId": subject3_id,
            "subjectId": subject3_id,
            "daily": {
                "2024-01-15": {
                    "present": 24,
                    "absent": 2,
                    "late": 0,
                    "total": 26,
                    "percentage": 92.31,
                    "teacherId": teacher_id,
                }
            },
        }
    )

    # Test the endpoint
    response = await client.get(
        "/analytics/global", headers=teacher_token_header(str(teacher_id))
    )

    assert response.status_code == 200
    data = response.json()

    # Verify response structure
    assert "attendance" in data
    assert "riskCount" in data
    assert "topSubjects" in data

    # Verify calculations
    # Subject 1 avg: (22+23)/(26+26) * 100 = 45/52 * 100 = 86.54%
    # Subject 2 avg: 18/26 * 100 = 69.23%
    # Subject 3 avg: 24/26 * 100 = 92.31%
    # Overall avg: (86.54 + 69.23 + 92.31) / 3 = 82.69%
    assert data["attendance"] > 80
    assert data["attendance"] < 85

    # Risk count: subjects with < 75% (only Subject 2)
    assert data["riskCount"] == 1

    # Top subjects should be sorted by percentage (descending)
    assert len(data["topSubjects"]) == 3
    assert (
        data["topSubjects"][0]["attendancePercentage"]
        >= data["topSubjects"][1]["attendancePercentage"]
    )
    assert (
        data["topSubjects"][1]["attendancePercentage"]
        >= data["topSubjects"][2]["attendancePercentage"]
    )

    # Verify subject details
    assert data["topSubjects"][0]["subjectName"] == "Physics"
    assert data["topSubjects"][0]["attendancePercentage"] == 92.31


@pytest.mark.asyncio
async def test_global_stats_no_subjects(client: AsyncClient, db, teacher_token_header):
    """Test global stats when teacher has no subjects"""
    teacher_id = ObjectId()

    response = await client.get(
        "/analytics/global", headers=teacher_token_header(str(teacher_id))
    )

    assert response.status_code == 200
    data = response.json()
    print(f"DEBUG DATA: {data}")

    assert data["attendance"] == 0.0
    assert data["riskCount"] == 0
    assert data["topSubjects"] == []


@pytest.mark.asyncio
async def test_global_stats_no_attendance_data(
    client: AsyncClient, db, teacher_token_header
):
    """Test global stats when subjects have no attendance records"""
    teacher_id = ObjectId()
    subject_id = ObjectId()

    await db.subjects.insert_one(
        {
            "_id": subject_id,
            "name": "Computer Science",
            "code": "CS101",
            "professor_ids": [teacher_id],
        }
    )

    response = await client.get(
        "/analytics/global", headers=teacher_token_header(str(teacher_id))
    )

    assert response.status_code == 200
    data = response.json()

    # Should return empty stats when no attendance data exists
    assert data["attendance"] == 0.0
    assert data["riskCount"] == 0
    assert data["topSubjects"] == []


@pytest.mark.asyncio
async def test_global_stats_non_teacher(client: AsyncClient, db, student_token_header):
    """Test that non-teachers cannot access global stats"""
    student_id = ObjectId()

    response = await client.get(
        "/analytics/global", headers=student_token_header(str(student_id))
    )

    assert response.status_code == 403
    assert "Only teachers" in response.json()["detail"]


def _mock_dashboard_stats(monkeypatch, totals_by_range, today):
    async def fake_teacher_subjects(teacher_oid):
        return [{"_id": "subject-1"}]

    async def fake_totals(db, subject_ids, start_date, end_date):
        return totals_by_range.get(
            (start_date, end_date),
            {"present": 0, "absent": 0, "late": 0, "total": 0},
        )

    monkeypatch.setattr(analytics, "_get_teacher_subjects", fake_teacher_subjects)
    monkeypatch.setattr(analytics, "_get_attendance_totals", fake_totals)
    monkeypatch.setattr(analytics, "school_today", lambda: today)


async def _call_dashboard_stats():
    return await analytics.get_dashboard_stats(
        {"id": str(ObjectId()), "role": "teacher"},
    )


@pytest.mark.parametrize(
    "present,trend,increase,trend_change",
    [(90, "up", True, 5), (80, "down", False, -5), (85, "neutral", False, 0)],
)
@pytest.mark.asyncio
async def test_dashboard_stats_today_trend(
    monkeypatch, present, trend, increase, trend_change
):
    today = date(2026, 1, 7)
    yesterday = date(2026, 1, 6)
    _mock_dashboard_stats(
        monkeypatch,
        {
            (today, today): {
                "present": present,
                "absent": 100 - present,
                "late": 0,
                "total": 100,
            },
            (yesterday, yesterday): {
                "present": 85,
                "absent": 15,
                "late": 0,
                "total": 100,
            },
        },
        today,
    )

    result = await _call_dashboard_stats()

    assert result["timeframe"] == "today"
    assert result["trend"] == trend
    assert result["increase"] is increase
    assert result["trendChange"] == trend_change


@pytest.mark.asyncio
async def test_dashboard_stats_week_fallback_trend(monkeypatch):
    # Wednesday: compare Mon-Wed with the previous Mon-Wed only.
    today = date(2026, 1, 7)
    _mock_dashboard_stats(
        monkeypatch,
        {
            (date(2026, 1, 5), today): {
                "present": 240,
                "absent": 60,
                "late": 0,
                "total": 300,
            },
            (date(2025, 12, 29), date(2025, 12, 31)): {
                "present": 210,
                "absent": 90,
                "late": 0,
                "total": 300,
            },
        },
        today,
    )

    result = await _call_dashboard_stats()

    assert result["timeframe"] == "week"
    assert result["attendanceRate"] == 80
    assert result["trend"] == "up"
    assert result["increase"] is True
    assert result["trendChange"] == 10


@pytest.mark.asyncio
async def test_dashboard_stats_today_without_prior_data_is_unknown(monkeypatch):
    today = date(2026, 1, 7)
    _mock_dashboard_stats(
        monkeypatch,
        {
            (today, today): {
                "present": 90,
                "absent": 10,
                "late": 0,
                "total": 100,
            }
        },
        today,
    )

    result = await _call_dashboard_stats()

    assert result["timeframe"] == "today"
    assert result["trend"] == "unknown"
    assert result["increase"] is None
    assert result["trendChange"] is None


@pytest.mark.asyncio
async def test_dashboard_stats_no_data_is_unknown(monkeypatch):
    _mock_dashboard_stats(monkeypatch, {}, date(2026, 1, 7))

    result = await _call_dashboard_stats()

    assert result["attendanceRate"] == 0
    assert result["trend"] == "unknown"
    assert result["increase"] is None
    assert result["trendChange"] is None
