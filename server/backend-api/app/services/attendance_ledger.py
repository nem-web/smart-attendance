"""Durable subject/day marks. All writes and projections share a transaction."""

from datetime import datetime, timezone

from fastapi import HTTPException
from pymongo import ReturnDocument, UpdateOne

from app.services.attendance_daily import save_daily_summary


def is_subject_teacher(subject: dict | None, user_id) -> bool:
    """Return True if user_id matches the subject's teacher_id or professor_ids."""
    if not isinstance(subject, dict) or user_id is None:
        return False
    normalized_user_id = str(user_id).strip()
    if not normalized_user_id:
        return False

    allowed_teachers: set[str] = set()
    professor_ids = subject.get("professor_ids")
    if isinstance(professor_ids, (list, tuple, set)):
        for pid in professor_ids:
            if pid is not None:
                normalized_pid = str(pid).strip()
                if normalized_pid:
                    allowed_teachers.add(normalized_pid)

    teacher_id = subject.get("teacher_id")
    if teacher_id is not None:
        normalized_teacher_id = str(teacher_id).strip()
        if normalized_teacher_id:
            allowed_teachers.add(normalized_teacher_id)

    return normalized_user_id in allowed_teachers


def mark_id(subject, student, day):
    return f"day:{subject}:{student}:{day}"


def mark_document(subject, student, day, present, method):
    # Period zero is reserved for the daily API. Never collapse legacy periods.
    return {
        "_id": mark_id(subject, student, day),
        "subject_id": subject,
        "class_id": subject,
        "student_id": student,
        "date": day,
        "period": 0,
        "present": present,
        "status": "present" if present else "absent",
        "method": method,
    }


def counts(present, absent):
    total = present + absent
    return {
        "present": present,
        "absent": absent,
        "total": total,
        "percentage": round(100 * present / total, 2) if total else 0,
    }


def previous_mark(entry, day):
    """Use a provable legacy last mark only. Never infer a mixed history."""
    att = entry.get("attendance", {})
    if any(r.get("date") == day for r in entry.get("attendanceRecords", [])):
        raise HTTPException(409, "Reconcile legacy scan history before editing")
    if att.get("lastMarkedAt") != day or not att.get("total"):
        return None
    for field, value in (("present", True), ("absent", False)):
        if att.get(field) == att["total"]:
            return value
    raise HTTPException(409, "Ambiguous attendance needs reconciliation")


async def record_marks(
    db,
    subject,
    day,
    marks,
    *,
    teacher=None,
    method="confirm",
    qr_receipt=None,
    scan_audit=None,
    preserve_existing_present: bool = False,
):
    """Only an authorized confirmation can change an existing mark."""
    if not marks:
        return
    now = datetime.now(timezone.utc)

    async def commit(session):
        # Touch the subject before reading marks so concurrent writers serialize.
        # with_transaction retries write conflicts using a fresh snapshot.
        course = await db.subjects.find_one_and_update(
            {"_id": subject},
            {"$inc": {"attendanceRevision": 1}},
            return_document=ReturnDocument.AFTER,
            session=session,
        )
        if course is None:
            raise HTTPException(404, "Subject not found")
        # Verify ownership again against the same snapshot as the roster and mark.
        if qr_receipt is not None and not is_subject_teacher(
            course, qr_receipt.get("teacher_id")
        ):
            raise HTTPException(403, "Teacher no longer owns this course")
        if teacher is not None and str(teacher) not in {
            str(pid) for pid in course.get("professor_ids", [])
        }:
            raise HTTPException(403, "You do not have access to this subject")
        roster = {s["student_id"]: s for s in course.get("students", [])}
        if marks.keys() - roster.keys():
            raise HTTPException(400, "Student not enrolled in this subject")

        query = {"subject_id": subject, "date": day, "period": 0}
        by_user = {}
        async for row in db.attendance.find(query, session=session):
            uid = row["student_id"]
            if row["_id"] != mark_id(subject, uid, day):
                raise HTTPException(409, "Unreconciled legacy mark")
            by_user[uid] = row
        summary = await db.attendance_daily.find_one(
            {"subjectId": subject}, {f"daily.{day}": 1}, session=session
        )
        prior = (summary or {}).get("daily", {}).get(day, {})
        if prior and (
            prior.get("total") != len(by_user)
            or prior.get("present") != sum(r["present"] for r in by_user.values())
        ):
            raise HTTPException(409, "Reconcile this legacy school day before editing")

        updates, records, events = [], [], []
        for student, present in marks.items():
            entry = roster[student]
            att = entry.get("attendance", {})
            old = by_user.get(student)
            previous = old["present"] if old else previous_mark(entry, day)
            if preserve_existing_present and not present and previous is True:
                continue
            if previous is not None and teacher is None:
                if method == "socket":
                    continue
                raise HTTPException(
                    409, "Attendance already marked for this course today"
                )

            if old and previous == present and old.get("marked_by") == teacher:
                continue

            p = att.get("present", 0) + int(present) - int(previous is True)
            a = att.get("absent", 0) + int(not present) - int(previous is False)
            if min(p, a) < 0:
                raise HTTPException(409, "Attendance counters need reconciliation")
            projection = {
                **att,
                **counts(p, a),
                "lastMarkedAt": max(day, att.get("lastMarkedAt") or ""),
            }
            if teacher is not None:
                projection["lastConfirmedBy"] = str(teacher)
            updates.append(
                UpdateOne(
                    {"_id": subject, "students.student_id": student},
                    {"$set": {"students.$.attendance": projection}},
                )
            )
            row = mark_document(subject, student, day, present, method)
            row.update(marked_by=teacher, updated_at=now)
            records.append(
                UpdateOne(
                    {"_id": row["_id"]},
                    {
                        "$set": {k: v for k, v in row.items() if k != "_id"},
                        "$setOnInsert": {"created_at": now},
                    },
                    upsert=True,
                )
            )
            by_user[student] = row
            scan = (scan_audit or {}).get(student, {})
            events.append(
                {
                    "studentId": student,
                    "method": method,
                    "scanTime": scan.get("timestamp") or now.isoformat(),
                    **{
                        key: scan[key]
                        for key in (
                            "sessionId",
                            "distance",
                            "isProxy",
                            "latitude",
                            "longitude",
                            "fallbackReason",
                        )
                        if key in scan
                    },
                    "present": present,
                    "markedBy": teacher,
                }
            )

        if not updates:
            return
        await db.subjects.bulk_write(updates, session=session)
        if records:
            await db.attendance.bulk_write(records, session=session)
            await db.attendance_logs.update_one(
                {"subjectId": subject, "date": day},
                {
                    "$setOnInsert": {"createdAt": now},
                    "$push": {"students": {"$each": events}},
                },
                upsert=True,
                session=session,
            )
        if qr_receipt is not None:
            await db.qr_attendance.insert_one(qr_receipt, session=session)
        present_count = sum(row["present"] for row in by_user.values())
        await save_daily_summary(
            subject_id=subject,
            teacher_id=teacher
            or prior.get("teacherId")
            or next(iter(course.get("professor_ids", [])), None),
            record_date=day,
            present=present_count,
            absent=len(by_user) - present_count,
            database=db,
            session=session,
        )

    async with await db.client.start_session() as session:
        await session.with_transaction(commit)
