"""Session-bound QR issuance and durable, per-student check-ins."""

import logging
import time
from datetime import datetime, timezone

import jwt
from bson import ObjectId
from fastapi import HTTPException
from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError, PyMongoError

from app.db.mongo import db
from app.db.nonce_store import consume_nonce, release_nonce
from app.services import attendance_socket_service as sessions
from app.services import qr_fallback
from app.services.attendance_ledger import is_subject_teacher, record_marks
from app.utils.geo import calculate_distance
from app.utils.school_time import school_today
from app.utils.qr_token import QR_TOKEN_TTL_SECONDS, create_qr_token, decode_qr_token

logger = logging.getLogger(__name__)
qr_attendance_col = db["qr_attendance"]


async def ensure_qr_attendance_indexes():
    await qr_attendance_col.create_index(
        [("student_id", ASCENDING), ("course_id", ASCENDING), ("date", ASCENDING)],
        unique=True,
        name="unique_qr_attendance_student_course_date",
    )


async def generate_qr_for_course(course_id, teacher_id, session_id, generation):
    if not ObjectId.is_valid(course_id):
        raise HTTPException(400, "Invalid course_id")
    course_id = str(ObjectId(course_id))
    async with sessions._acquire_session_lock(session_id):
        sessions.require_qr_session(session_id, course_id, teacher_id, generation)
        course = await db.subjects.find_one(
            {"_id": ObjectId(course_id)}, {"professor_ids": 1, "teacher_id": 1}
        )
        if not is_subject_teacher(course, teacher_id):
            raise HTTPException(403, "You do not teach this subject")
        token = create_qr_token(course_id, teacher_id, session_id, generation)
        # JWT expiry is in whole seconds. Do not advertise the rounded-off time.
        return {
            "qr_token": token,
            "expires_in_seconds": decode_qr_token(token)["exp"] - time.time(),
        }


def verified_claims(token):
    try:
        claims = decode_qr_token(token)
        age = time.time() - claims["timestamp"] / 1000
        if not 0 <= age < QR_TOKEN_TTL_SECONDS:
            raise jwt.ExpiredSignatureError()
        if not all(
            isinstance(claims[key], str) and claims[key]
            for key in ("course_id", "teacher_id", "session_id", "generation", "nonce")
        ) or not ObjectId.is_valid(claims["course_id"]):
            raise jwt.InvalidTokenError()
        return claims
    except jwt.ExpiredSignatureError:
        # 401 is reserved for login failures by the frontend's refresh interceptor.
        raise HTTPException(400, "QR code expired. Scan the current code.")
    except (jwt.InvalidTokenError, TypeError, ValueError, OverflowError):
        raise HTTPException(400, "Invalid QR token")


def scan_audit(session_id, live, course, location):
    config = course.get("location") or {}
    lat, lon = live.get("lat"), live.get("lon")
    if not (lat or lon):
        lat = config.get("lat")
        lon = config.get("long", config.get("lon", config.get("lng")))
    distance = 0.0
    if location and lat is not None and lon is not None and (lat or lon):
        distance = calculate_distance(
            float(lat), float(lon), location["lat"], location["lng"]
        )
    return {
        "sessionId": session_id,
        "distance": distance,
        "isProxy": distance > float(config.get("radius", 50)),
        "latitude": (location or {}).get("lat"),
        "longitude": (location or {}).get("lng"),
    }


async def validate_qr_and_mark(
    qr_token: str,
    student_id: str,
    location: dict | None = None,
    *,
    expected_course: str | None = None,
    expected_session: str | None = None,
) -> dict:
    if not ObjectId.is_valid(student_id):
        raise HTTPException(400, "Invalid student_id")
    student_oid = ObjectId(student_id)
    student_id = str(student_oid)
    claims = verified_claims(qr_token)
    course_oid = ObjectId(claims["course_id"])
    course_id = str(course_oid)
    session_id = claims["session_id"]
    if (expected_course is not None and expected_course != course_id) or (
        expected_session is not None and expected_session != session_id
    ):
        raise HTTPException(403, "QR does not match the requested session")

    day = school_today().isoformat()
    key = {"student_id": student_id, "course_id": course_id, "date": day}
    existing = await qr_attendance_col.find_one(key)
    if existing or isinstance(
        await db.attendance.find_one(
            {
                "subject_id": course_oid,
                "student_id": student_oid,
                "date": day,
                "period": 0,
            }
        ),
        dict,
    ):
        raise HTTPException(409, "Attendance already marked for this course today")

    # Stop/rejoin uses this same lock. Never accept a previous generation even
    # if the teacher reuses the room name before the displayed token expires.
    async with sessions._acquire_session_lock(session_id):
        live = sessions.require_qr_session(
            session_id, course_id, claims["teacher_id"], claims["generation"]
        )
        course = await db.subjects.find_one({"_id": course_oid})
        if not is_subject_teacher(course, claims["teacher_id"]):
            raise HTTPException(403, "Teacher no longer owns this course")
        if not any(
            s.get("student_id") == student_oid for s in course.get("students") or []
        ):
            raise HTTPException(400, "Student not enrolled in this subject")
        try:
            await ensure_qr_attendance_indexes()
        except PyMongoError as exc:
            raise HTTPException(503, "QR attendance temporarily unavailable") from exc

        audit = scan_audit(session_id, live, course, location)
        if time.time() >= claims["exp"]:
            raise HTTPException(400, "QR code expired. Scan the current code.")

        # One displayed QR is shared by the class. Each student gets one use.
        nonce_key = f"{claims['nonce']}:{student_id}"
        if not await consume_nonce(nonce_key):
            raise HTTPException(
                409, "QR code already used. Check attendance before retrying."
            )

        # The reason describes the session's equipment. It is never evidence
        # against the student, so it does not affect proxy_suspected.
        fallback = qr_fallback.receipt(live)
        record = {
            **key,
            "_id": ObjectId(),
            "marked_at": datetime.now(timezone.utc).isoformat(),
            "method": "qr_fallback" if fallback else "qr",
            **({"fallback": fallback} if fallback else {}),
            "nonce": claims["nonce"],
            "session_id": session_id,
            "teacher_id": claims["teacher_id"],
            "qr_issued_at_ms": claims["timestamp"],
            "location": location,
            "proxy_suspected": audit["isProxy"],
            "distance": audit["distance"],
        }
        try:
            await record_marks(
                db,
                course_oid,
                day,
                {student_oid: True},
                method="qr_fallback" if fallback else "signed_qr",
                qr_receipt=record,
                scan_audit={
                    student_oid: {
                        **audit,
                        **({"fallbackReason": fallback["reason"]} if fallback else {}),
                    }
                },
            )
        except DuplicateKeyError as exc:
            raise HTTPException(
                409, "Attendance already marked for this course today"
            ) from exc
        except Exception:
            await release_nonce(nonce_key)
            raise

    # The mark is committed. A notification failure must not suggest that
    # the student needs to retry, or enqueue a second write on socket close.
    try:
        await notify_scan(record, student_oid, claims["generation"])
    except Exception:
        logger.exception("Could not deliver committed attendance to the live room")
    record["_id"] = str(record["_id"])
    return record


async def notify_scan(record, student_oid, generation):
    student = (
        await db.students.find_one({"userId": student_oid}, {"name": 1, "roll": 1})
        or {}
    )
    # The lookup may have outlived the original room. Check immediately
    # before emitting, and tag the event for clients that rejoin in transit.
    try:
        sessions.require_qr_session(
            record["session_id"], record["course_id"], record["teacher_id"], generation
        )
    except HTTPException:
        return
    location = record["location"] or {}
    await sessions.sio.emit(
        "student_scanned",
        {
            "sessionId": record["session_id"],
            "generation": generation,
            "subjectId": record["course_id"],
            "student": {
                "id": str(student_oid),
                "name": student.get("name", "Unknown"),
                "roll": student.get("roll", ""),
            },
            "timestamp": record["marked_at"],
            "location": {"lat": location.get("lat"), "lon": location.get("lng")},
            "is_proxy_suspected": record["proxy_suspected"],
            "distance": record["distance"],
        },
        room=record["session_id"],
    )
