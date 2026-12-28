import base64
import logging
import time
from typing import Dict

from bson import ObjectId
from bson import errors as bson_errors
from fastapi import (
    APIRouter,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
    Query,
    status,
)
from pymongo import UpdateOne

from geopy.distance import geodesic
from app.core.config import (
    ML_CONFIDENT_THRESHOLD,
    ML_UNCERTAIN_THRESHOLD,
    RATE_LIMIT_ATTENDANCE_MARK,
)
from app.api.deps import get_current_teacher
from app.db.mongo import db
from app.services.attendance_daily import (
    save_daily_summary,
    save_marked_students,
)
from app.services.attendance import log_grouped_attendance
from app.services.ml_client import ml_client
from app.schemas.attendance import AttendanceConfirm
from app.utils.geo import calculate_distance
from app.schemas.attendance import QRAttendanceRequest
from app.core.security import get_current_user
from app.utils.jwt_token import decode_jwt
from app.utils.school_time import school_now, school_today
from fastapi import Depends

from app.services.attendance_socket_service import stop_and_save_session, sio

# Import WebAuthn verification
from app.services.webauthn_service import verify_auth_response, get_rp_id
from webauthn.helpers import parse_authentication_credential_json

# Import rate limiter
from app.core.limiter import limiter, get_teacher_rate_limit_key

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/attendance", tags=["Attendance"])


@router.post("/stop-session/{session_id}")
async def stop_session(session_id: str, current_user: dict = Depends(get_current_user)):
    """
    Manually stop session, flush buffer, and close.
    """
    if current_user["role"] not in ["teacher", "admin"]:
        raise HTTPException(status_code=403, detail="Unauthorized")

    return await stop_and_save_session(session_id)


@router.websocket("/ws/{session_id}")
async def websocket_endpoint(
    websocket: WebSocket, session_id: str, token: str = Query(...)
):
    """
    WebSocket endpoint for real-time attendance marking.
    Streams incremental match results as faces are processed.
    """
    await websocket.accept()

    # 1. Authenticate
    try:
        # decode_jwt might raise exception if token invalid
        payload = decode_jwt(token)
        if payload.get("type") != "access":
            logger.warning("WebSocket authentication failed: non-access token")
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        user_id = payload.get("user_id")
        if not user_id:
            logger.warning("WebSocket authentication failed: No user_id")
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        # Verify user exists
        user = await db.users.find_one({"_id": ObjectId(user_id)})
        # Only teachers/admins should be marking attendance this way
        if not user or user.get("role") not in ["teacher", "admin"]:
            logger.warning(f"WebSocket forbidden for user {user_id}")
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

    except Exception as e:
        logger.error(f"WebSocket authentication error: {e}")
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    last_process_time = 0
    min_process_interval = 0.5  # Limit to ~2 FPS per client to prevent flooding

    try:
        while True:
            # 2. Receive JSON command
            # Expected format:
            # {"command": "process_frame", "image": "base64...", "subject_id": "..."}
            data = await websocket.receive_json()
            command = data.get("command")

            if command == "ping":
                await websocket.send_json({"type": "pong"})
                continue

            # 3. Process Frame
            if command == "process_frame":
                current_time = time.time()
                if current_time - last_process_time < min_process_interval:
                    # Drop frame if sending too fast
                    # Send completion so client clears in-flight flag
                    await websocket.send_json({"type": "complete", "status": "ignored"})
                    continue
                last_process_time = current_time

                image_b64 = data.get("image")
                subject_id = data.get("subject_id")
                matched_results = []
                unmatched_results = []

                if not image_b64 or not subject_id:
                    await websocket.send_json(
                        {"type": "error", "message": "Missing image or subject_id"}
                    )
                    continue

                try:
                    # Strip header
                    if "," in image_b64:
                        _, image_b64 = image_b64.split(",", 1)

                    # Detect Faces
                    # Using same parameters as mark_attendance
                    ml_response = await ml_client.detect_faces(
                        image_base64=image_b64,
                        min_face_area_ratio=0.01,
                        num_jitters=3,
                        model="hog",
                    )

                    if not ml_response.get("success"):
                        await websocket.send_json(
                            {
                                "type": "error",
                                "message": ml_response.get("error", "ML Error"),
                            }
                        )
                        continue

                    faces = ml_response.get("faces", [])
                    count = len(faces)

                    # Notify start of processing
                    # Use 'processing' status as requested
                    await websocket.send_json(
                        {
                            "type": "processing_started",
                            "status": "processing",
                            "matched": [],
                            "pending": count,
                        }
                    )

                    if count == 0:
                        await websocket.send_json(
                            {
                                "type": "complete",
                                "status": "complete",
                                "matched": [],
                                "unmatched": [],
                            }
                        )
                        continue

                    # Fetch Candidates
                    try:
                        subject_oid = ObjectId(subject_id)
                        subject = await db.subjects.find_one(
                            {"_id": subject_oid},
                            {"students": 1, "professor_ids": 1},
                        )
                    except bson_errors.InvalidId:
                        subject = None

                    if not subject:
                        await websocket.send_json(
                            {"type": "error", "message": "Subject not found"}
                        )
                        continue

                    if user.get("role") != "admin" and user["_id"] not in subject.get(
                        "professor_ids", []
                    ):
                        logger.warning(
                            f"Subject mismatch for user {user_id}. "
                            f"Subject: {subject_id}"
                        )
                        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
                        return

                    student_user_ids = [
                        s["student_id"]
                        for s in subject.get("students", [])
                        if s.get("verified", False)
                    ]

                    students_cursor = db.students.find(
                        {
                            "userId": {"$in": student_user_ids},
                            "verified": True,
                            "face_embeddings": {"$exists": True, "$ne": []},
                        }
                    )
                    students_list = await students_cursor.to_list(length=500)

                    candidate_embeddings = []
                    for s in students_list:
                        candidate_embeddings.append(
                            {
                                "student_id": str(s["userId"]),
                                "embeddings": s["face_embeddings"],
                            }
                        )

                    for i, face in enumerate(faces):
                        match_resp = await ml_client.match_faces(
                            query_embedding=face["embedding"],
                            candidate_embeddings=candidate_embeddings,
                            threshold=ML_UNCERTAIN_THRESHOLD,
                        )

                        if not match_resp.get("success"):
                            raise RuntimeError(
                                match_resp.get("error", "ML match failed")
                            )

                        match_data = match_resp.get("match") or {}
                        best_student_id = match_data.get("student_id")
                        distance = match_data.get("distance", 1.0)
                        confidence = match_data.get("confidence", 0.0)

                        status_str = "unknown"
                        student_details = None

                        match_found = False
                        if best_student_id:
                            # Verify thresholds
                            if distance < ML_CONFIDENT_THRESHOLD:
                                status_str = "present"
                                match_found = True
                            elif distance < ML_UNCERTAIN_THRESHOLD:
                                status_str = "uncertain"
                                match_found = True

                            if match_found:
                                matched_student = next(
                                    (
                                        s
                                        for s in students_list
                                        if str(s["userId"]) == best_student_id
                                    ),
                                    None,
                                )
                                if matched_student:
                                    user_info = await db.users.find_one(
                                        {"_id": matched_student["userId"]},
                                        {"name": 1, "roll": 1},
                                    )
                                    student_details = {
                                        "id": str(matched_student["userId"]),
                                        "name": matched_student.get("name")
                                        or (
                                            user_info.get("name")
                                            if user_info
                                            else "Unknown"
                                        ),
                                        "roll": user_info.get("roll")
                                        if user_info
                                        else "",
                                    }

                        # Check liveness
                        is_live = face.get("is_live")  # Don't default to True!
                        if is_live is False:
                            status_str = "spoof"
                            student_details = None
                        elif is_live is None:
                            status_str = "unknown"
                            student_details = None
                            logger.warning(f"Face live check returned None (index {i})")

                        result_item = {
                            "box": {
                                "top": face["location"].get("top"),
                                "right": face["location"].get("right"),
                                "bottom": face["location"].get("bottom"),
                                "left": face["location"].get("left"),
                            },
                            "status": status_str,
                            "distance": round(distance, 4) if best_student_id else None,
                            "confidence": round(confidence, 3)
                            if best_student_id
                            else None,
                            "student": student_details,
                        }

                        if status_str == "present" or status_str == "uncertain":
                            matched_results.append(result_item)
                        else:
                            unmatched_results.append(result_item)

                        # Send incremental update per face
                        await websocket.send_json(
                            {
                                "type": "match_update",
                                "match": result_item,
                                "pending": count - (i + 1),
                            }
                        )

                    # Final Complete Message
                    await websocket.send_json(
                        {
                            "type": "complete",
                            "status": "complete",
                            "matched": matched_results,
                            "unmatched": unmatched_results,
                        }
                    )

                except Exception as ex:
                    logger.error(f"Error processing frame: {ex}", exc_info=True)
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": f"Processing failed: {str(ex)}",
                        }
                    )
                    await websocket.send_json(
                        {
                            "type": "complete",
                            "status": "failed",
                            "matched": matched_results,
                            "unmatched": unmatched_results,
                        }
                    )

    except WebSocketDisconnect:
        logger.info(f"WebSocket disconnected: {session_id}")


def _parse_object_id(value: str, field_name: str) -> ObjectId:
    """
    Parse a string value to ObjectId, raising HTTPException on failure.

    Args:
        value: The string value to parse
        field_name: The field name for error messages

    Returns:
        ObjectId: The parsed ObjectId

    Raises:
        HTTPException: If the value is not a valid ObjectId
    """
    if not value:
        raise HTTPException(status_code=400, detail=f"{field_name} is required")
    try:
        return ObjectId(value)
    except bson_errors.InvalidId:
        raise HTTPException(status_code=400, detail=f"Invalid {field_name}")


def _parse_object_id_list(
    values: list[str], field_name: str
) -> tuple[list[ObjectId], set[ObjectId]]:
    """
    Parse a list of string values to ObjectIds with deduplication.

    Args:
        values: List of string values to parse
        field_name: The field name for error messages

    Returns:
        tuple: (list of ObjectIds, set of ObjectIds for deduplication)

    Raises:
        HTTPException: If any value is not a valid ObjectId
    """
    oid_list = []
    oid_set = set()

    for val in values:
        try:
            oid = ObjectId(val)
            oid_list.append(oid)
            oid_set.add(oid)
        except bson_errors.InvalidId:
            raise HTTPException(
                status_code=400, detail=f"Invalid ObjectId in {field_name}: {val}"
            )

    return oid_list, oid_set


@router.post("/mark-qr")
@limiter.limit(RATE_LIMIT_ATTENDANCE_MARK)
async def mark_attendance_qr(
    payload: QRAttendanceRequest,
    request: Request,
    response: Response,
    current_user: dict = Depends(get_current_user),
):
    """
    Mark attendance via QR code with geofencing check and date validation.

    Validates:
    - subjectId exists
    - date is today (prevents scanning old screenshots)
    - token is valid
    - student location within allowed radius

    Updates:
    - subjects.students.attendance array (adds attendance record)
    - subjects.students.present_count (increments counter)
    """
    if current_user["role"] != "student":
        raise HTTPException(status_code=403, detail="Only students can mark attendance")

    # Fetch full user document for biometrics
    try:
        user_id = ObjectId(current_user["id"])
        user_doc = await db.users.find_one({"_id": user_id})
        if not user_doc:
            raise HTTPException(status_code=404, detail="Student not found")
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid user ID")

    # -------------------------------------------------------------------------
    # WebAuthn Verification
    # -------------------------------------------------------------------------
    if payload.webauthn_credential:
        origin = request.headers.get("origin")
        rp_id = get_rp_id(origin)
        try:
            credential_model = parse_authentication_credential_json(
                payload.webauthn_credential
            )
            # Pass the full user_doc, which has _id and webauthn_credentials
            await verify_auth_response(user_doc, credential_model, origin, rp_id)
        except Exception as e:
            raise HTTPException(
                status_code=400, detail=f"Biometric verification failed: {str(e)}"
            )
    elif (
        user_doc.get("webauthn_credentials")
        and len(user_doc["webauthn_credentials"]) > 0
    ):
        # If user has registered biometrics, they MUST use them.
        raise HTTPException(status_code=400, detail="Biometric authentication required")

    student_oid = user_id
    subject_id = payload.subjectId

    if not ObjectId.is_valid(subject_id):
        raise HTTPException(status_code=400, detail="Invalid subject ID")

    subject_oid = ObjectId(subject_id)

    # Validate that the QR code was made today, in the school's time zone
    from datetime import datetime, timezone

    try:
        qr_date = datetime.fromisoformat(payload.date.replace("Z", "+00:00"))
        if qr_date.tzinfo:
            qr_date = qr_date.astimezone(school_now().tzinfo)

        if qr_date.date() != school_today():
            raise HTTPException(
                status_code=400,
                detail=(
                    "Expired Session: QR code is not from today. "
                    "Please scan a fresh QR code."
                ),
            )
    except (ValueError, AttributeError) as e:
        raise HTTPException(status_code=400, detail=f"Invalid date format: {str(e)}")

    # 1. Fetch Subject & Location
    subject = await db.subjects.find_one({"_id": subject_oid})
    if not subject:
        raise HTTPException(status_code=404, detail="Subject not found")

    # 2. Geofencing Check
    is_proxy_suspected = False
    dist = 0.0

    # Try to get live session location first from socket service
    # This allows for dynamic location updates per session
    from app.services.attendance_socket_service import session_locations

    session_loc = session_locations.get(payload.sessionId)

    logger.debug("Session id: %s, session_loc: %s", payload.sessionId, session_loc)

    teacher_lat = 0.0
    teacher_lon = 0.0
    radius = 50.0  # Default radius

    location_cfg = subject.get("location")
    if location_cfg:
        radius = float(location_cfg.get("radius", 50.0))

    if session_loc and "lat" in session_loc and "lon" in session_loc:
        teacher_lat = float(session_loc["lat"])
        teacher_lon = float(session_loc["lon"])
        # If static location has radius configured, use it, else default 50
    elif location_cfg:
        # Fallback to static subject location
        teacher_lat = float(location_cfg.get("lat", 0.0))
        # Note: field name inconsistency possible: 'long' vs 'lon' vs 'lng'
        teacher_lon = float(
            location_cfg.get("long")
            or location_cfg.get("lon")
            or location_cfg.get("lng")
            or 0.0
        )

    logger.debug(
        "teacher_lat=%s, teacher_lon=%s, student_lat=%s, student_lon=%s",
        teacher_lat,
        teacher_lon,
        payload.latitude,
        payload.longitude,
    )

    if teacher_lat != 0.0 and teacher_lon != 0.0:
        dist = calculate_distance(
            teacher_lat, teacher_lon, payload.latitude, payload.longitude
        )
        logger.debug("Calculated distance=%s, radius=%s", dist, radius)

        if dist > radius:
            is_proxy_suspected = True
            logger.debug("Proxy suspected for session %s", payload.sessionId)
    else:
        logger.debug("Skipping distance calculation: teacher location is 0.0")

    # 3. Mark Attendance (Update Subject)
    today = school_today().isoformat()

    # Check if student has already marked attendance today for this subject
    existing_subject = await db.subjects.find_one(
        {
            "_id": subject_oid,
            "students": {
                "$elemMatch": {
                    "student_id": student_oid,
                    "attendance.lastMarkedAt": today,
                }
            },
        }
    )

    if existing_subject:
        raise HTTPException(
            status_code=409, detail="Attendance already marked for today"
        )

    # Update the student's attendance in the subject document
    # 1. Push attendance record to the attendance array
    # 2. Increment present counter
    # 3. Update lastMarkedAt
    # Note: attendanceRecords array will grow over time. For production use,
    # consider archiving old records or using a separate collection for
    # historical data to avoid hitting MongoDB's 16MB document size limit.
    attendance_record = {
        "date": today,
        "status": "Proxy" if is_proxy_suspected else "Present",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "method": "qr",
    }

    update_query = {
        "$push": {"students.$.attendanceRecords": attendance_record},
        "$inc": {
            "students.$.attendance.total": 1,
        },
        "$set": {"students.$.attendance.lastMarkedAt": today},
    }

    if not is_proxy_suspected:
        update_query["$inc"]["students.$.attendance.present"] = 1
    else:
        update_query["$inc"]["students.$.attendance.absent"] = 1

    result = await db.subjects.update_one(
        {"_id": subject_oid, "students.student_id": student_oid},
        update_query,
    )

    if result.modified_count == 0:
        raise HTTPException(
            status_code=404,
            detail="Student not enrolled in this subject or already marked",
        )

    # 4. Save audit record including is_proxy_suspected
    # Use a dedicated attendance_logs collection to store audit events,
    # avoiding unbounded growth and schema changes on the nested students
    # array in subjects.

    timestamp_iso = datetime.now(timezone.utc).isoformat()

    await log_grouped_attendance(
        subject_id=subject_oid,
        date_str=today,
        students=[
            {
                "studentId": student_oid,
                "scanTime": timestamp_iso,
                "method": "qr",
                "sessionId": payload.sessionId,
                "token": payload.token,
                "latitude": payload.latitude,
                "longitude": payload.longitude,
                "distance": dist,
                "isProxy": is_proxy_suspected,
            }
        ],
    )

    # Need student info for socket event
    student_info = await db.students.find_one({"userId": student_oid})
    student_name = student_info.get("name", "Unknown") if student_info else "Unknown"
    student_roll = student_info.get("roll", "") if student_info else ""

    # Emit to teacher's room
    await sio.emit(
        "student_scanned",
        {
            "student": {
                "name": student_name,
                "roll": student_roll,
                "id": str(student_oid),
            },
            "timestamp": timestamp_iso,
            "location": {
                "lat": payload.latitude,
                "lon": payload.longitude,
            },
            "is_proxy_suspected": is_proxy_suspected,
            "distance": dist,
        },
        room=payload.sessionId,
    )

    return {
        "message": "Attendance marked successfully",
        "proxy_suspected": is_proxy_suspected,
        "distance": dist,
    }


@router.post("/mark")
@limiter.limit(
    RATE_LIMIT_ATTENDANCE_MARK,
    key_func=get_teacher_rate_limit_key,
    override_defaults=True,
)
async def mark_attendance(request: Request, response: Response, payload: Dict):
    """
    Mark attendance by detecting faces in classroom image

    payload:
    {
      "image": "data:image/jpeg;base64,...",
      "subject_id": "..."
    }

    headers:
    {
      "X-Device-ID": "unique-device-uuid"
    }
    """
    # Extract device ID from header
    device_id = request.headers.get("X-Device-ID")
    if not device_id:
        raise HTTPException(status_code=400, detail="X-Device-ID header is required")

    # Extract user from Authorization header
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authorization required")

    try:
        token = auth_header.split(" ")[1]
        decoded = decode_jwt(token)
        user_id = decoded.get("user_id")
        user_role = decoded.get("role")

        if not user_id:
            logger.error("Token missing user_id")
            raise ValueError("user_id is required")

    except Exception as e:
        logger.error(f"Authentication failed: {str(e)}")
        raise HTTPException(status_code=401, detail="Invalid token")

    # Check device binding - ONLY for students
    # Teachers and admins are exempt from device binding
    if user_role == "student":
        try:
            user = await db.users.find_one({"_id": ObjectId(user_id)})
            if not user:
                raise HTTPException(status_code=401, detail="User not found")

            trusted_device_id = user.get("trusted_device_id")

            # Case A: First time (no trusted device set) - Auto-bind and allow
            if not trusted_device_id:
                logger.info(
                    "First-time device detected for user %s: %s. Auto-binding device.",
                    user_id,
                    device_id,
                )
                await db.users.update_one(
                    {"_id": ObjectId(user_id)},
                    {"$set": {"trusted_device_id": device_id}},
                )
            # Case B: Device matches
            elif trusted_device_id == device_id:
                logger.debug("Device match for user %s", user_id)
            # Case C: Device mismatch - Require OTP verification
            else:
                logger.warning(
                    "Device mismatch for user %s. Trusted: %s, Current: %s",
                    user_id,
                    trusted_device_id,
                    device_id,
                )
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "New device detected. "
                        "Please verify with OTP sent to your email."
                    ),
                )
        except bson_errors.InvalidId:
            raise HTTPException(status_code=400, detail="Invalid user ID")
    else:
        logger.debug(
            "Skipping device binding check for non-student user %s with role: %s",
            user_id,
            user_role,
        )

    image_b64 = payload.get("image")
    subject_id = payload.get("subject_id")

    if not image_b64 or not subject_id:
        raise HTTPException(status_code=400, detail="image and subject_id required")

    # Load subject
    try:
        subject = await db.subjects.find_one(
            {"_id": ObjectId(subject_id)}, {"students": 1, "location": 1}
        )
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid subject ID format")

    if not subject:
        raise HTTPException(404, "Subject not found")

    # Geofencing Check
    location_cfg = subject.get("location")
    if (
        location_cfg
        and location_cfg.get("lat") is not None
        and location_cfg.get("long") is not None
    ):
        req_lat = payload.get("latitude")
        req_long = payload.get("longitude")

        if req_lat is None or req_long is None:
            raise HTTPException(
                status_code=400,
                detail="Location coordinates (latitude, longitude) required",
            )

        try:
            student_pos = (float(req_lat), float(req_long))
            class_pos = (float(location_cfg["lat"]), float(location_cfg["long"]))
            # Default radius 50m if not set
            allowed_radius = float(location_cfg.get("radius", 50))

            if allowed_radius <= 0:
                raise ValueError("Radius must be positive")

            dist = geodesic(class_pos, student_pos).meters

            if dist > allowed_radius:
                raise HTTPException(
                    status_code=403,
                    detail="You are too far from the classroom.",
                )
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Invalid coordinates format")

    student_user_ids = [
        s["student_id"] for s in subject.get("students", []) if s.get("verified", False)
    ]

    # Strip base64 header
    if "," in image_b64:
        _, image_b64 = image_b64.split(",", 1)

    try:
        _ = base64.b64decode(image_b64)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid base64 image")

    # Call ML service to detect faces
    try:
        ml_response = await ml_client.detect_faces(
            image_base64=image_b64, min_face_area_ratio=0.01, num_jitters=3, model="hog"
        )

        if not ml_response.get("success"):
            raise HTTPException(
                status_code=500,
                detail=f"ML service error: {ml_response.get('error', 'Unknown error')}",
            )

        detected_faces = ml_response.get("faces", [])

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to detect faces: {str(e)}")

    if not detected_faces:
        return {"faces": [], "count": 0}

    # Load students of this subject with embeddings
    students_cursor = db.students.find(
        {
            "userId": {"$in": student_user_ids},
            "verified": True,
            "face_embeddings": {"$exists": True, "$ne": []},
        }
    )

    students = await students_cursor.to_list(length=500)

    # Prepare candidate embeddings for batch matching
    candidate_embeddings = []
    for student in students:
        candidate_embeddings.append(
            {
                "student_id": str(student["userId"]),
                "embeddings": student["face_embeddings"],
            }
        )

    # Call ML service to match faces
    try:
        match_response = await ml_client.batch_match(
            detected_faces=[
                {"embedding": face["embedding"]} for face in detected_faces
            ],
            candidate_embeddings=candidate_embeddings,
            confident_threshold=ML_CONFIDENT_THRESHOLD,
            uncertain_threshold=ML_UNCERTAIN_THRESHOLD,
        )

        if not match_response.get("success"):
            raise HTTPException(
                status_code=500,
                detail=(
                    f"ML service error: {match_response.get('error', 'Unknown error')}"
                ),  # noqa: E501
            )

        matches = match_response.get("matches", [])

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to match faces: {str(e)}")

    # Build results
    results = []
    logger.info("Faces detected: %d", len(detected_faces))

    for i, (face, match) in enumerate(zip(detected_faces, matches)):
        student_id = match.get("student_id")
        distance = match.get("distance")
        status = match.get("status")  # "present" or "unknown"

        # Find student details
        best_match = None
        if student_id:
            best_match = next(
                (s for s in students if str(s["userId"]) == student_id), None
            )

        # Determine status based on config thresholds
        if distance < ML_CONFIDENT_THRESHOLD:
            status = "present"
        elif distance < ML_UNCERTAIN_THRESHOLD:
            status = "uncertain"
        else:
            status = "unknown"
            best_match = None

        # Check for Liveness (Anti-Spoofing)
        is_live = face.get("is_live", True)
        if not is_live:
            status = "spoof"
            best_match = None
            logger.warning("Spoof detected for face index %d", i)

        logger.debug(
            "Match: %s distance=%.4f is_live=%s",
            best_match["name"] if best_match else "NONE",
            distance,
            is_live,
        )

        # Get user details
        user = None
        if best_match:
            user = await db.users.find_one(
                {"_id": best_match["userId"]}, {"name": 1, "roll": 1}
            )

        # Build result
        location = face.get("location", {})
        results.append(
            {
                "box": {
                    "top": location.get("top"),
                    "right": location.get("right"),
                    "bottom": location.get("bottom"),
                    "left": location.get("left"),
                },
                "status": status,
                "distance": None if not best_match else round(distance, 4),
                "confidence": None
                if not best_match
                else round(max(0.0, 1.0 - distance), 3),
                "student": None
                if not best_match
                else {
                    "id": str(best_match["userId"]),
                    "roll": user.get("roll") if user else None,
                    "name": best_match["name"],
                },
            }
        )

    return {"faces": results, "count": len(results)}


@router.post("/confirm")
async def confirm_attendance(
    payload: AttendanceConfirm,
    current_teacher: dict = Depends(get_current_teacher),
):
    """
    Confirm attendance for students after manual review

    Only a teacher of the subject can confirm, and only for enrolled students.

    payload:
    {
      "subject_id": "...",
      "date": "2025-01-01",
      "present_students": ["id1", "id2", ...],
      "absent_students": ["id3", "id4", ...]
    }

    response:
    - present_updated / absent_updated are counts of unique IDs submitted
      after deduplication (not the count of DB rows modified).
    """
    subject_id = payload.subject_id
    present_students = payload.present_students or []
    absent_students = payload.absent_students or []
    selected_date = payload.date

    try:
        subject_oid = ObjectId(subject_id)
    except (bson_errors.InvalidId, TypeError):
        raise HTTPException(status_code=400, detail="Invalid subject_id")

    present_oids = []
    for sid in present_students:
        try:
            present_oids.append(ObjectId(sid))
        except (bson_errors.InvalidId, TypeError):
            raise HTTPException(
                status_code=400, detail=f"Invalid ObjectId in present_students: {sid}"
            )

    absent_oids = []
    for sid in absent_students:
        try:
            absent_oids.append(ObjectId(sid))
        except (bson_errors.InvalidId, TypeError):
            raise HTTPException(
                status_code=400, detail=f"Invalid ObjectId in absent_students: {sid}"
            )

    present_set = set(present_students)
    absent_set = set(absent_students)
    overlap = present_set.intersection(absent_set)
    if overlap:
        raise HTTPException(
            status_code=400,
            detail="Students cannot be both present and absent",
        )

    subject = await db.subjects.find_one(
        {"_id": subject_oid}, {"professor_ids": 1, "students": 1}
    )
    if not subject:
        raise HTTPException(status_code=404, detail="Subject not found")

    teacher_id = current_teacher["id"]
    if teacher_id not in subject.get("professor_ids", []):
        raise HTTPException(
            status_code=403, detail="You do not have access to this subject"
        )

    enrolled = {str(s.get("student_id")) for s in subject.get("students", [])}
    submitted = {str(oid) for oid in present_oids + absent_oids}
    not_enrolled = sorted(submitted - enrolled)
    if not_enrolled:
        raise HTTPException(
            status_code=400,
            detail=f"Students not enrolled in this subject: {', '.join(not_enrolled)}",
        )

    # Kept as a string: the attendance object is returned as JSON to teachers
    confirmed_by = str(teacher_id)

    att_date = (selected_date or school_today()).isoformat()
    today = att_date

    # Mark PRESENT students
    await db.subjects.update_one(
        {"_id": subject_oid},
        {
            "$inc": {
                "students.$[p].attendance.present": 1,
                "students.$[p].attendance.total": 1,
            },
            "$set": {"students.$[p].attendance.lastMarkedAt": att_date},
        },
        array_filters=[
            {
                "p.student_id": {"$in": present_oids},
                "p.attendance.lastMarkedAt": {"$ne": att_date},
            }
        ],
    )

    # Mark ABSENT students
    await db.subjects.update_one(
        {"_id": subject_oid},
        {
            "$inc": {
                "students.$[a].attendance.absent": 1,
                "students.$[a].attendance.total": 1,
            },
            "$set": {"students.$[a].attendance.lastMarkedAt": att_date},
        },
        array_filters=[
            {
                "a.student_id": {"$in": absent_oids},
                "a.attendance.lastMarkedAt": {"$ne": att_date},
            }
        ],
    )

    # Recalculate percentages and record the teacher for all submitted students,
    # also those already marked today (for example by QR), whose counters stay
    all_updated_oids = set(present_oids) | set(absent_oids)
    if all_updated_oids:
        # Refetch to get updated totals
        updated_subj = await db.subjects.find_one({"_id": subject_oid}, {"students": 1})
        if updated_subj and "students" in updated_subj:
            bulk_ops = []
            for s in updated_subj["students"]:
                if s["student_id"] in all_updated_oids:
                    att = s.get("attendance", {})
                    total = att.get("total", 0)
                    present = att.get("present", 0)
                    percentage = (present / total * 100) if total > 0 else 0.0

                    bulk_ops.append(
                        UpdateOne(
                            {
                                "_id": subject_oid,
                                "students.student_id": s["student_id"],
                            },
                            {
                                "$set": {
                                    "students.$.attendance.percentage": percentage,
                                    "students.$.attendance.lastConfirmedBy": (
                                        confirmed_by
                                    ),
                                }
                            },
                        )
                    )
            if bulk_ops:
                await db.subjects.bulk_write(bulk_ops)

    # --- Integration with Optimized Attendance Logs ---
    # Log the students who are marked PRESENT
    updated_logs_doc = None
    if present_oids:
        from datetime import datetime, UTC

        current_time_iso = datetime.now(UTC).isoformat()

        log_students = []
        for pid in present_oids:
            log_students.append(
                {
                    "studentId": pid,
                    "scanTime": current_time_iso,
                    "method": "Manual_or_Offline_Sync",
                    "isProxy": False,
                    "markedBy": teacher_id,
                }
            )

        updated_logs_doc = await log_grouped_attendance(
            subject_id=subject_oid,
            date_str=today,
            teacher_id=teacher_id,
            students=log_students,
        )

    await save_marked_students(subject_oid, today, absent=absent_oids)

    # Calculate daily totals from the logs if available, otherwise just use curr batch
    # To be accurate for multiple batches (offline syncs)

    total_present_today = len(present_set)

    # If we have logs, we can get the true count of present students for the day
    if updated_logs_doc and "students" in updated_logs_doc:
        unique_present = set(str(s["studentId"]) for s in updated_logs_doc["students"])
        total_present_today = len(unique_present)
    else:
        # Try fetch if logs exist but weren't updated in this call
        # (e.g. only absent students sent)
        existing_logs = await db.attendance_logs.find_one(
            {"subjectId": subject_oid, "date": today}
        )
        if existing_logs and "students" in existing_logs:
            unique_present = set(str(s["studentId"]) for s in existing_logs["students"])
            total_present_today = len(unique_present)

    # Correctly calculate absent students based on total enrollment
    # This fixes the issue where offline partial syncs overwrite 'absent' with 0
    total_enrolled = len(subject.get("students", []))
    absent_count = max(0, total_enrolled - total_present_today)

    await save_daily_summary(
        subject_id=subject_oid,
        teacher_id=teacher_id,
        record_date=today,
        present=total_present_today,
        absent=absent_count,
    )

    return {
        "ok": True,
        "present_updated": len(present_set),
        "absent_updated": len(absent_set),
    }

    return {
        "ok": True,
        "present_updated": len(present_set),
        "absent_updated": len(absent_set),
    }
