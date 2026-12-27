from datetime import date

import pytest
from bson import ObjectId
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_confirm_attendance_invalid_subject_id_returns_400(
    client: AsyncClient, login_teacher
):
    response = await client.post(
        "/attendance/confirm",
        headers=await login_teacher(ObjectId()),
        json={
            "subject_id": "not-an-object-id",
            "date": str(date.today()),
            "present_students": [],
            "absent_students": [],
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid subject_id"


@pytest.mark.asyncio
async def test_confirm_attendance_invalid_student_id_returns_400(
    client: AsyncClient, login_teacher
):
    response = await client.post(
        "/attendance/confirm",
        headers=await login_teacher(ObjectId()),
        json={
            "subject_id": str(ObjectId()),
            "date": str(date.today()),
            "present_students": ["bad-student-id"],
            "absent_students": [],
        },
    )

    assert response.status_code == 400
    assert (
        response.json()["detail"]
        == "Invalid ObjectId in present_students: bad-student-id"
    )


@pytest.mark.asyncio
async def test_confirm_attendance_invalid_absent_student_id_returns_400(
    client: AsyncClient, login_teacher
):
    response = await client.post(
        "/attendance/confirm",
        headers=await login_teacher(ObjectId()),
        json={
            "subject_id": str(ObjectId()),
            "date": str(date.today()),
            "present_students": [],
            "absent_students": ["bad-student-id"],
        },
    )

    assert response.status_code == 400
    assert (
        response.json()["detail"]
        == "Invalid ObjectId in absent_students: bad-student-id"
    )


@pytest.mark.asyncio
async def test_confirm_attendance_overlap_students_returns_400(
    client: AsyncClient, login_teacher
):
    student_id = ObjectId()

    response = await client.post(
        "/attendance/confirm",
        headers=await login_teacher(ObjectId()),
        json={
            "subject_id": str(ObjectId()),
            "date": str(date.today()),
            "present_students": [str(student_id)],
            "absent_students": [str(student_id)],
        },
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Students cannot be both present and absent"


@pytest.mark.asyncio
async def test_confirm_attendance_deduplicates_ids_and_writes_summary(
    client: AsyncClient, db, login_teacher
):
    subject_id = ObjectId()
    teacher_id = ObjectId()
    present_student = ObjectId()
    absent_student = ObjectId()

    await db.subjects.insert_one(
        {
            "_id": subject_id,
            "professor_ids": [teacher_id],
            "students": [
                {
                    "student_id": present_student,
                    "attendance": {
                        "present": 0,
                        "absent": 0,
                        "lastMarkedAt": "1970-01-01",
                    },
                },
                {
                    "student_id": absent_student,
                    "attendance": {
                        "present": 0,
                        "absent": 0,
                        "lastMarkedAt": "1970-01-01",
                    },
                },
            ],
        }
    )

    response = await client.post(
        "/attendance/confirm",
        headers=await login_teacher(teacher_id),
        json={
            "subject_id": str(subject_id),
            "date": str(date.today()),
            "present_students": [str(present_student), str(present_student)],
            "absent_students": [str(absent_student), str(absent_student)],
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["present_updated"] == 1
    assert data["absent_updated"] == 1

    subject = await db.subjects.find_one({"_id": subject_id})
    today = date.today().isoformat()

    present_record = next(
        student
        for student in subject["students"]
        if student["student_id"] == present_student
    )
    absent_record = next(
        student
        for student in subject["students"]
        if student["student_id"] == absent_student
    )

    assert present_record["attendance"]["present"] == 1
    assert present_record["attendance"]["lastMarkedAt"] == today
    assert absent_record["attendance"]["absent"] == 1
    assert absent_record["attendance"]["lastMarkedAt"] == today

    summary = await db.attendance_daily.find_one({"subjectId": subject_id})
    assert summary is not None
    assert today in summary["daily"]
    daily_record = summary["daily"][today]
    assert daily_record["teacherId"] == teacher_id
    assert daily_record["present"] == 1
    assert daily_record["absent"] == 1
    assert daily_record["total"] == 2


@pytest.mark.asyncio
async def test_confirm_records_the_teacher_for_students_already_marked_today(
    client: AsyncClient, db, login_teacher
):
    """A QR scan earlier that day keeps its counters, but the teacher is recorded."""
    subject_id = ObjectId()
    teacher_id = ObjectId()
    scanned = ObjectId()
    absent = ObjectId()
    today = date.today().isoformat()
    marked = {"total": 1, "lastMarkedAt": today, "lastConfirmedBy": "someone else"}

    await db.subjects.insert_one(
        {
            "_id": subject_id,
            "professor_ids": [ObjectId(), teacher_id],
            "students": [
                {
                    "student_id": scanned,
                    "attendance": {"present": 1, "absent": 0, **marked},
                },
                {
                    "student_id": absent,
                    "attendance": {"present": 0, "absent": 1, **marked},
                },
            ],
        }
    )

    response = await client.post(
        "/attendance/confirm",
        headers=await login_teacher(teacher_id),
        json={
            "subject_id": str(subject_id),
            "date": today,
            "present_students": [str(scanned)],
            "absent_students": [str(absent)],
        },
    )
    assert response.status_code == 200

    subject = await db.subjects.find_one({"_id": subject_id})
    first, second = [s["attendance"] for s in subject["students"]]
    assert first["lastConfirmedBy"] == second["lastConfirmedBy"] == str(teacher_id)
    assert (first["present"], first["total"]) == (1, 1)
    assert (second["absent"], second["total"]) == (1, 1)
