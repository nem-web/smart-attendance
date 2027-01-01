from pymongo.errors import DuplicateKeyError
import uuid
from fastapi import APIRouter, HTTPException, BackgroundTasks, Query, Request, Response
from fastapi.responses import RedirectResponse
from authlib.integrations.starlette_client import OAuth
from datetime import datetime, timedelta, timezone
import secrets
import os
import jwt
from bson import ObjectId
from bson.errors import InvalidId
from app.utils.jwt_token import (
    create_access_token,
    create_refresh_token,
    decode_jwt,
    generate_session_id,
    hash_session_id,
    hash_refresh_token,
)
from urllib.parse import quote

from ...schemas.auth import (
    RegisterRequest,
    UserResponse,
    LoginRequest,
    RefreshTokenRequest,
    RegisterResponse,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    VerifyOtpRequest,
    VerifyOtpResponse,
    ResetPasswordRequest,
    ResetPasswordResponse,
)
from ...schemas.device_binding import (
    SendDeviceBindingOtpRequest,
    SendDeviceBindingOtpResponse,
    VerifyDeviceBindingOtpRequest,
    VerifyDeviceBindingOtpResponse,
)
from ...core.security import hash_password, verify_password
from ...services.institution_access import (
    email_match_query,
    normalize_email,
    require_student_institution,
)
from ...services.parent_invitation import consume_registration_invitation
from ...services.parent_relationship import write_relationship_audit

# from ...core.email import send_verification_email
from ...core.email import BrevoEmailService
from ...core.config import (
    RATE_LIMIT_LOGIN,
    RATE_LIMIT_REGISTER,
    build_verification_link,
)
from ...db.mongo import db
from ...core.limiter import limiter, get_client_ip_for_rate_limit
import logging

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["Auth"])
oauth = OAuth()

# NOTE: Rate limiter uses slowapi's get_remote_address() which extracts IP from
# request.client. For production deployments behind reverse proxies
# (nginx, load balancer), ensure the proxy forwards the real client IP via
# X-Forwarded-For header and configure trusted proxy middleware in main.py to
# parse it correctly. Otherwise, all requests will be rate-limited by proxy IP.
# See: https://slowapi.readthedocs.io/en/latest/#using-x-forwarded-for


@router.post("/register", response_model=RegisterResponse)
@limiter.limit(
    RATE_LIMIT_REGISTER,
    key_func=get_client_ip_for_rate_limit,
    override_defaults=True,
)
async def register(
    request: Request,
    response: Response,
    payload: RegisterRequest,
    background_tasks: BackgroundTasks,
):
    # Preserve existing registration behaviour for non-parent roles.
    if payload.role == "parent" and not (
        payload.invitation_token and payload.invitation_token.strip()
    ):
        raise HTTPException(
            status_code=400,
            detail="Invalid, expired, or already-used parent invitation",
        )

    if payload.role != "parent":
        existing = await db.users.find_one({"email": payload.email})

        if existing:
            raise HTTPException(status_code=400, detail="Email already registered")

    # Generate random verification link
    verification_token = secrets.token_urlsafe(32)
    verification_expiry = datetime.now(timezone.utc) + timedelta(hours=24)

    if len(payload.password.encode("utf-8")) > 72:
        raise HTTPException(
            status_code=400,
            detail="Password too long. Please use at most 72 characters",
        )

    user_doc = {
        "name": payload.name,
        "email": payload.email,
        "password_hash": hash_password(payload.password),
        "role": payload.role,
        "college_name": payload.college_name,
        "is_verified": os.getenv("ENVIRONMENT") == "development",
        "verification_token": verification_token,
        "verification_expiry": verification_expiry,
        "created_at": datetime.now(timezone.utc),
        "trusted_device_id": None,
    }
    # Insert into users collection
    try:
        if payload.role == "parent":
            # Parent accounts must complete email verification.
            user_doc["is_verified"] = False
            created_user_id = ObjectId()
            user_doc["_id"] = created_user_id
            normalized_email = normalize_email(payload.email)
            user_doc["email"] = normalized_email
            user_doc["email_normalized"] = normalized_email

            async with await db.client.start_session() as session:

                async def register_parent(transaction_session):
                    invitation = await consume_registration_invitation(
                        db,
                        payload.invitation_token,
                        payload.email,
                        user_id=created_user_id,
                        session=transaction_session,
                    )

                    if not invitation:
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                "Invalid, expired, or already-used parent invitation"
                            ),
                        )

                    existing = await db.users.find_one(
                        {
                            "$or": [
                                {"email_normalized": normalized_email},
                                {"email": email_match_query(normalized_email)},
                            ]
                        },
                        session=transaction_session,
                    )

                    if existing:
                        raise HTTPException(
                            status_code=400,
                            detail="Unable to complete parent registration",
                        )

                    insert_result = await db.users.insert_one(
                        user_doc, session=transaction_session
                    )

                    student_id = invitation.get("student_id")
                    institution_id = invitation.get("institution_id")
                    relationship_id = None

                    if student_id is not None and institution_id is not None:
                        try:
                            student = await require_student_institution(
                                db,
                                student_id,
                                institution_id,
                                session=transaction_session,
                            )
                        except HTTPException as exc:
                            raise HTTPException(
                                status_code=400,
                                detail=(
                                    "Invalid, expired, or already-used "
                                    "parent invitation"
                                ),
                            ) from exc

                        relationship_id = ObjectId()
                        now = invitation["used_at"]
                        await db.parent_relationships.insert_one(
                            {
                                "_id": relationship_id,
                                "parent_id": created_user_id,
                                "student_id": student["_id"],
                                "institution_id": institution_id,
                                "invitation_id": invitation["_id"],
                                "issued_by": invitation.get("issued_by"),
                                "status": "pending",
                                "created_at": now,
                                "verified_at": None,
                                "verified_by": None,
                                "revoked_at": None,
                                "revoked_by": None,
                            },
                            session=transaction_session,
                        )

                    await write_relationship_audit(
                        db,
                        action="invitation_consumed_registration",
                        actor_id=created_user_id,
                        institution_id=institution_id,
                        student_id=student_id,
                        relationship_id=relationship_id,
                        invitation_id=invitation["_id"],
                        session=transaction_session,
                    )

                    return insert_result

                result = await session.with_transaction(register_parent)
        else:
            result = await db.users.insert_one(user_doc)

        created_user_id = result.inserted_id

    except HTTPException:
        raise
    except DuplicateKeyError as e:
        if payload.role == "parent":
            raise HTTPException(
                status_code=400,
                detail="Unable to complete parent registration",
            ) from e
        raise HTTPException(status_code=500, detail="Failed to create user") from e
    except Exception as e:
        raise HTTPException(status_code=500, detail="Failed to create user") from e

    # Insert into role specific collections
    try:
        if payload.role == "student":
            student_doc = {
                "userId": created_user_id,
                "name": payload.name,
                "email": payload.email,
                "college_name": payload.college_name,
                "branch": payload.branch,
                "roll": payload.roll,
                "year": payload.year,
                "created_at": datetime.now(timezone.utc),
            }
            await db.students.insert_one(student_doc)

        elif payload.role == "teacher":
            if not payload.employee_id:
                raise HTTPException(status_code=400, detail="Employee ID required")
            if not payload.phone:
                raise HTTPException(status_code=400, detail="Phone number required")

            teacher_doc = {
                "userId": created_user_id,
                "employee_id": payload.employee_id,
                "college_name": payload.college_name,
                "phone": payload.phone,
                "branch": payload.branch,
                "subjects": [],
                "avatarUrl": None,
                "department": None,
                "settings": {
                    "theme": "Light",
                    "notifications": {
                        "push": True,
                        "inApp": True,
                        "sound": False,
                    },
                    "emailPreferences": [],
                    "thresholds": {
                        "warningVal": 75,
                        "safeVal": 85,
                    },
                    "faceSettings": {
                        "sensitivity": 80,
                        "liveness": True,
                    },
                },
                "createdAt": datetime.now(timezone.utc),
                "updatedAt": datetime.now(timezone.utc),
            }

            await db.teachers.insert_one(teacher_doc)

    except HTTPException:
        await db.users.delete_one({"_id": created_user_id})
        raise
    except Exception as e:
        await db.users.delete_one({"_id": created_user_id})
        raise HTTPException(
            status_code=500, detail=f"Failed to create role-specific record: {str(e)}"
        )

    # The account is kept when no link can be built, so the user can ask for
    # another email once BACKEND_BASE_URL is configured.
    verify_link = build_verification_link(verification_token)
    if verify_link:
        background_tasks.add_task(
            BrevoEmailService.send_verification_email,
            user_doc["email"],
            payload.name,
            verify_link,
        )

    logger.info(f"User registered successfully: {user_doc['email']}")

    return {
        "user_id": str(result.inserted_id),
        "email": user_doc["email"],
        "role": payload.role,
        "name": payload.name,
        "college_name": payload.college_name,
    }


@router.post("/login", response_model=UserResponse)
@limiter.limit(
    RATE_LIMIT_LOGIN,
    key_func=get_client_ip_for_rate_limit,
    override_defaults=True,
)
async def login(request: Request, response: Response, payload: LoginRequest):
    logger.info(f"Login request received for email: {payload.email}")
    email = payload.email

    user = await db.users.find_one({"email": payload.email})
    if not user:
        user = await db.users.find_one(
            {"email_normalized": normalize_email(payload.email)}
        )

    # 1. Find user with this email
    if not user:
        raise HTTPException(status_code=401, detail="User not found")

    # 2. Verify the password of the user
    if not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Wrong Password")

    # 3. Check if user is verified or not
    if not user.get("is_verified", False):
        raise HTTPException(status_code=403, detail="Please verify your email first..")

    # 4. General login does not enforce QR-specific device binding.
    # Students can log in from any permitted device (e.g. laptop or phone).
    device_id = request.headers.get("X-Device-ID") or str(uuid.uuid4())

    # 6. Generate session ID and tokens
    session_id = generate_session_id()
    access_token = create_access_token(
        user_id=str(user["_id"]),
        role=user["role"],
        email=user["email"],
        session_id=session_id,
    )
    refresh_token = create_refresh_token(
        user_id=str(user["_id"]), session_id=session_id
    )

    refresh_token_hash = hash_refresh_token(refresh_token)
    refresh_token_expires_at = datetime.now(timezone.utc) + timedelta(days=7)

    await db.refresh_tokens.insert_one(
        {
            "user_id": user["_id"],
            "token_hash": refresh_token_hash,
            "session_id": session_id,
            "created_at": datetime.now(timezone.utc),
            "expires_at": refresh_token_expires_at,
            "revoked": False,
        }
    )

    update_data = {
        "current_active_session": hash_session_id(session_id),
        "session_created_at": datetime.now(timezone.utc),
    }

    await db.users.update_one(
        {"_id": user["_id"]},
        {"$set": update_data},
    )

    logger.info(f"New session created for user: {payload.email}")

    # Return the device_id so the frontend can store it
    return {
        "user_id": str(user["_id"]),
        "email": email,
        "role": user["role"],
        "name": user["name"],
        "college_name": user.get("college_name", ""),
        "token": access_token,
        "refresh_token": refresh_token,
        "device_id": device_id,  # <-- NEW: Send back the device ID
    }


@router.post("/refresh-token", response_model=UserResponse)
@limiter.limit("5/minute")
async def refresh_token_endpoint(
    request: Request, response: Response, payload: RefreshTokenRequest
):
    try:
        decoded = decode_jwt(payload.refresh_token)
        if decoded.get("type") != "refresh":
            raise HTTPException(status_code=401, detail="Invalid token type")

        user_id = decoded.get("user_id")
        session_id = decoded.get("session_id")

        user = await db.users.find_one({"_id": ObjectId(user_id)})
        if not user:
            raise HTTPException(status_code=401, detail="User not found")

        refresh_token_hash = hash_refresh_token(payload.refresh_token)
        stored_token = await db.refresh_tokens.find_one_and_update(
            {
                "user_id": user["_id"],
                "token_hash": refresh_token_hash,
                "revoked": False,
            },
            {"$set": {"revoked": True}},
        )

        if not stored_token:
            err_detail = "Invalid or revoked refresh token"
            raise HTTPException(status_code=401, detail=err_detail)

        normalized_expiry = _normalize_expiry(stored_token.get("expires_at"))
        if normalized_expiry is None or normalized_expiry < datetime.now(timezone.utc):
            await db.refresh_tokens.update_one(
                {"_id": stored_token["_id"]}, {"$set": {"revoked": True}}
            )
            raise HTTPException(status_code=401, detail="Refresh token expired")

        if session_id:
            stored_session_hash = user.get("current_active_session")
            if not stored_session_hash or stored_session_hash != hash_session_id(
                session_id
            ):
                raise HTTPException(
                    status_code=401,
                    detail=(
                        "SESSION_CONFLICT: You have been logged out because "
                        "this account was logged in on another device"
                    ),
                )

        access_token = create_access_token(
            user_id=str(user["_id"]),
            role=user["role"],
            email=user["email"],
            session_id=session_id,
        )
        new_refresh_token = create_refresh_token(
            user_id=str(user["_id"]), session_id=session_id
        )

        new_refresh_token_hash = hash_refresh_token(new_refresh_token)
        new_refresh_token_expires_at = datetime.now(timezone.utc) + timedelta(days=7)

        await db.refresh_tokens.insert_one(
            {
                "user_id": user["_id"],
                "token_hash": new_refresh_token_hash,
                "session_id": session_id,
                "created_at": datetime.now(timezone.utc),
                "expires_at": new_refresh_token_expires_at,
                "revoked": False,
            }
        )

        return {
            "user_id": str(user["_id"]),
            "email": user["email"],
            "role": user["role"],
            "name": user["name"],
            "college_name": user.get("college_name", ""),
            "token": access_token,
            "refresh_token": new_refresh_token,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Refresh token error: %s: %s", type(e).__name__, e)
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")


# ----- Forgot Password flow (Issue #196, #226) -----

OTP_FAILED_ATTEMPTS_MAX = 5
"""Maximum failed OTP verification attempts before the
OTP is cleared (brute-force protection)."""

GENERIC_OTP_ERROR = "Invalid or expired OTP"
"""Generic error message for OTP failures to prevent email enumeration."""


def _generate_otp() -> str:
    """
    Generate a secure 6-digit numeric OTP.

    Returns:
        A zero-padded 6-character string of digits (e.g. "042731").
    """
    return f"{secrets.randbelow(10**6):06d}"


def _get_otp_expiry() -> datetime:
    """
    Return the datetime at which the current OTP will expire.

    Returns:
        A timezone-aware UTC datetime 10 minutes from now.
    """
    return datetime.now(timezone.utc) + timedelta(minutes=10)


def _normalize_expiry(dt: datetime | None) -> datetime | None:
    """
    Ensure expiry datetime is timezone-aware for comparison with UTC now.

    Args:
        dt: The expiry datetime from the database (may be naive).

    Returns:
        The same datetime with UTC tzinfo if it was naive; None if dt is None.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _clear_otp_fields() -> dict:
    """
    Build the $unset document to remove all OTP-related fields from a user.

    Includes legacy reset_otp so any plaintext OTP from older code is removed.
    """
    return {
        "$unset": {
            "reset_otp": 1,
            "reset_otp_hash": 1,
            "otp_expiry": 1,
            "otp_failed_attempts": 1,
        }
    }


@router.post("/forgot-password", response_model=ForgotPasswordResponse)
@limiter.limit("5/minute")  # Per IP: 5 OTP requests per minute
@limiter.limit("10/hour")  # Per IP: 10 OTP requests per hour
async def forgot_password(
    request: Request,
    response: Response,
    payload: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
) -> dict:
    """
    Request a password reset by sending a 6-digit OTP to the user's email.

    Generates a secure OTP, hashes it before storing, and enqueues an email via
    Brevo. Returns the same message whether the email exists or not to avoid
    email enumeration.

    Rate Limits:
    - 5 OTP requests per minute per IP
    - 10 OTP requests per hour per IP
    """
    user = await db.users.find_one({"email": payload.email})
    if not user:
        user = await db.users.find_one(
            {"email_normalized": normalize_email(payload.email)}
        )
    if not user:
        return ForgotPasswordResponse()

    otp = _generate_otp()
    otp_hash = hash_password(otp)
    otp_expiry = _get_otp_expiry()

    await db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {
                "reset_otp_hash": otp_hash,
                "otp_expiry": otp_expiry,
                "otp_failed_attempts": 0,
            }
        },
    )

    background_tasks.add_task(
        BrevoEmailService.send_otp_email,
        payload.email,
        user.get("name", "User"),
        otp,
    )

    logger.info("Password reset OTP sent for email: %s", payload.email)
    return ForgotPasswordResponse()


@router.post("/verify-otp", response_model=VerifyOtpResponse)
@limiter.limit("3/minute")  # Per IP: 3 attempts per minute
@limiter.limit("10/hour")  # Per IP: 10 attempts per hour
async def verify_otp(
    request: Request, response: Response, payload: VerifyOtpRequest
) -> dict:
    """
    Verify the OTP sent to the user's email.

    Returns a generic 400 error for invalid/expired OTP or unknown email to
    prevent enumeration. After 5 failed attempts, the OTP is cleared.

    Rate Limits:
    - 3 attempts per minute per IP
    - 10 attempts per hour per IP
    """
    user = await db.users.find_one({"email": payload.email})
    if not user:
        user = await db.users.find_one(
            {"email_normalized": normalize_email(payload.email)}
        )
    if not user:
        raise HTTPException(status_code=400, detail=GENERIC_OTP_ERROR)

    stored_otp_hash = user.get("reset_otp_hash")
    expiry = _normalize_expiry(user.get("otp_expiry"))
    failed_attempts = user.get("otp_failed_attempts", 0)

    if failed_attempts >= OTP_FAILED_ATTEMPTS_MAX:
        await db.users.update_one({"_id": user["_id"]}, _clear_otp_fields())
        raise HTTPException(status_code=400, detail=GENERIC_OTP_ERROR)

    if expiry is None or expiry < datetime.now(timezone.utc):
        await db.users.update_one(
            {"_id": user["_id"]},
            {"$inc": {"otp_failed_attempts": 1}},
        )
        new_attempts = failed_attempts + 1
        if new_attempts >= OTP_FAILED_ATTEMPTS_MAX:
            await db.users.update_one({"_id": user["_id"]}, _clear_otp_fields())
        raise HTTPException(status_code=400, detail=GENERIC_OTP_ERROR)

    if not stored_otp_hash or not verify_password(payload.otp, stored_otp_hash):
        await db.users.update_one(
            {"_id": user["_id"]},
            {"$inc": {"otp_failed_attempts": 1}},
        )
        new_attempts = failed_attempts + 1
        if new_attempts >= OTP_FAILED_ATTEMPTS_MAX:
            await db.users.update_one({"_id": user["_id"]}, _clear_otp_fields())
        raise HTTPException(status_code=400, detail=GENERIC_OTP_ERROR)

    return VerifyOtpResponse()


@router.post("/reset-password", response_model=ResetPasswordResponse)
@limiter.limit("3/minute")  # Per IP: 3 attempts per minute
@limiter.limit("10/hour")  # Per IP: 10 attempts per hour
async def reset_password(
    request: Request, response: Response, payload: ResetPasswordRequest
) -> dict:
    """
    Set a new password after OTP verification.

    Validates the OTP again (hashed comparison), then updates the password
    and clears all OTP-related fields. Returns a generic 400 for any
    validation failure to prevent email enumeration.

    Rate Limits:
    - 3 attempts per minute per IP
    - 10 attempts per hour per IP
    """
    user = await db.users.find_one({"email": payload.email})
    if not user:
        user = await db.users.find_one(
            {"email_normalized": normalize_email(payload.email)}
        )
    if not user:
        raise HTTPException(status_code=400, detail=GENERIC_OTP_ERROR)

    stored_otp_hash = user.get("reset_otp_hash")
    expiry = _normalize_expiry(user.get("otp_expiry"))
    failed_attempts = user.get("otp_failed_attempts", 0)

    if failed_attempts >= OTP_FAILED_ATTEMPTS_MAX:
        await db.users.update_one({"_id": user["_id"]}, _clear_otp_fields())
        raise HTTPException(status_code=400, detail=GENERIC_OTP_ERROR)

    if expiry is None or expiry < datetime.now(timezone.utc):
        await db.users.update_one(
            {"_id": user["_id"]},
            {"$inc": {"otp_failed_attempts": 1}},
        )
        new_attempts = failed_attempts + 1
        if new_attempts >= OTP_FAILED_ATTEMPTS_MAX:
            await db.users.update_one({"_id": user["_id"]}, _clear_otp_fields())
        raise HTTPException(status_code=400, detail=GENERIC_OTP_ERROR)

    if not stored_otp_hash or not verify_password(payload.otp, stored_otp_hash):
        await db.users.update_one(
            {"_id": user["_id"]},
            {"$inc": {"otp_failed_attempts": 1}},
        )
        new_attempts = failed_attempts + 1
        if new_attempts >= OTP_FAILED_ATTEMPTS_MAX:
            await db.users.update_one({"_id": user["_id"]}, _clear_otp_fields())
        raise HTTPException(status_code=400, detail=GENERIC_OTP_ERROR)

    new_hash = hash_password(payload.new_password)

    await db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {"password_hash": new_hash},
            **_clear_otp_fields(),
        },
    )

    logger.info("Password reset completed for email: %s", payload.email)
    return ResetPasswordResponse()


# Verify email route
@router.get("/verify-email")
async def verify_email(token: str = Query(...)):
    user = await db.users.find_one({"verification_token": token})
    if not user:
        raise HTTPException(status_code=400, detail="Invalid or expired token")

    # Check expiry
    expires_at = user.get("verification_expiry")
    if expires_at:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at and expires_at < datetime.now(timezone.utc):
            raise HTTPException(status_code=400, detail="Verification link expired")

    # await db.users.update_one(
    #     {"_id": user["_id"]},
    #     {
    #         "$set": {"is_verified": True},
    #         "$unset": {"verification_token": "", "verification_expiry": ""},  # nosec
    #     },
    # )

    await db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {"is_verified": True},
            "$unset": {  # nosec B105 - MongoDB unset operator, not a password
                "verification_token": 1,
                "verification_expiry": 1,
            },
        },
    )

    FRONTEND_BASE_URL = os.getenv("FRONTEND_BASE_URL", "http://localhost:5173").rstrip(
        "/"
    )
    return RedirectResponse(url=f"{FRONTEND_BASE_URL}/login?verified=true")


async def _send_resend_verification_email(
    user: dict,
    email: str,
    verification_token: str,
    verify_link: str,
):
    """Send verification email and restore previous token fields on failure."""
    try:
        await BrevoEmailService.send_verification_email(
            to_email=email,
            user=user.get("name", ""),
            verification_link=verify_link,
        )

    except Exception:
        logger.exception("Failed to resend verification email to %s", email)

        restore_set = {}
        restore_unset = {}

        for field in ("verification_token", "verification_expiry"):
            if field in user:
                restore_set[field] = user[field]
            else:
                restore_unset[field] = ""

        restore_update = {}
        if restore_set:
            restore_update["$set"] = restore_set
        if restore_unset:
            restore_update["$unset"] = restore_unset

        if restore_update:
            try:
                await db.users.update_one(
                    {
                        "_id": user["_id"],
                        "verification_token": verification_token,
                    },
                    restore_update,
                )
            except Exception:
                logger.exception("Failed to restore verification token for %s", email)


@router.post("/resend-verification")
@limiter.limit(
    "5/minute",
    key_func=get_client_ip_for_rate_limit,
    override_defaults=True,
)
@limiter.limit(
    "10/hour",
    key_func=get_client_ip_for_rate_limit,
    override_defaults=True,
)
async def resend_verification_email(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    email: str,
):
    """
    Resend verification email without exposing whether an account exists.
    """
    generic_response = {
        "message": "If an eligible account exists, a verification email will be sent."
    }

    user = await db.users.find_one({"email": email})

    # Do not reveal whether the account exists or is already verified.
    if not user or user.get("is_verified", False):
        return generic_response

    verification_token = secrets.token_urlsafe(32)
    verification_expiry = datetime.now(timezone.utc) + timedelta(hours=24)

    # Without a link to send, keep the token from the previous email working.
    verify_link = build_verification_link(verification_token)
    if not verify_link:
        return generic_response

    await db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {
                "verification_token": verification_token,
                "verification_expiry": verification_expiry,
            }
        },
    )

    background_tasks.add_task(
        _send_resend_verification_email,
        user,
        email,
        verification_token,
        verify_link,
    )

    return generic_response


oauth.register(
    name="google",
    client_id=os.getenv("GOOGLE_CLIENT_ID"),
    client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
    server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_kwargs={"scope": "openid email profile"},
)


@router.get("/google")
async def google_login(request: Request):
    redirect_uri = os.getenv("GOOGLE_REDIRECT_URI")
    logger.info(f"Initiating Google Login. Redirect URI: {redirect_uri}")
    if not redirect_uri:
        logger.error("GOOGLE_REDIRECT_URI is not set in environment!")
    return await oauth.google.authorize_redirect(request, redirect_uri)


# Login via google
@router.get("/google/callback")
async def google_callback(request: Request):
    logger.info("Received Google Callback")
    try:
        token = await oauth.google.authorize_access_token(request)
        logger.info("Google Access Token retrieved")
    except Exception as e:
        logger.error(f"Failed to retrieve Google Access Token: {e}")
        raise HTTPException(status_code=400, detail=f"Google Auth Failed: {e}")

    resp = await oauth.google.get(
        "https://www.googleapis.com/oauth2/v3/userinfo", token=token
    )
    google_user = resp.json()
    logger.info(f"Google User Info retrieved for: {google_user.get('email')}")

    email = google_user.get("email")
    if not email:
        raise HTTPException(
            status_code=400, detail="Unable to read email from Google account"
        )

    user = await db.users.find_one({"email": email})
    if not user:
        raise HTTPException(
            status_code=400,
            detail="No account associated with this Google email. Please sign up first.",  # noqa: E501
        )

    if user.get("role") == "parent" and google_user.get("email_verified") is not True:
        raise HTTPException(
            status_code=403,
            detail="Please verify your Google email first.",
        )

    if not user.get("is_verified", False):
        # Auto-verify user if logging in via Google
        await db.users.update_one(
            {"_id": user["_id"]},
            {
                "$set": {"is_verified": True},
                "$unset": {  # nosec B105 - MongoDB unset operator, not a password
                    "verification_token": 1,
                    "verification_expiry": 1,
                },
            },
        )
        logger.info(f"User auto-verified via Google Login: {email}")
        user["is_verified"] = True

    session_id = generate_session_id()
    access_token = create_access_token(
        user_id=str(user["_id"]),
        role=user["role"],
        email=user["email"],
        session_id=session_id,
    )
    refresh_token = create_refresh_token(
        user_id=str(user["_id"]), session_id=session_id
    )

    refresh_token_hash = hash_refresh_token(refresh_token)
    refresh_token_expires_at = datetime.now(timezone.utc) + timedelta(days=7)

    try:
        await db.refresh_tokens.insert_one(
            {
                "user_id": user["_id"],
                "token_hash": refresh_token_hash,
                "session_id": session_id,
                "created_at": datetime.now(timezone.utc),
                "expires_at": refresh_token_expires_at,
                "revoked": False,
            }
        )

        await db.users.update_one(
            {"_id": user["_id"]},
            {
                "$set": {
                    "current_active_session": hash_session_id(session_id),
                    "session_created_at": datetime.now(timezone.utc),
                }
            },
        )
    except Exception as exc:
        logger.error(
            "Failed to update session for OAuth user %s: %s",
            email,
            exc,
        )
        raise HTTPException(
            status_code=500,
            detail="Could not create session, please try again.",
        )

    logger.info(f"New session created for OAuth user: {email}")

    FRONTEND_BASE_URL = os.getenv("FRONTEND_BASE_URL", "http://localhost:5173").rstrip(
        "/"
    )

    redirect_url = (
        f"{FRONTEND_BASE_URL}/oauth-callback"
        f"#token={quote(access_token)}"
        f"&refresh_token={quote(refresh_token)}"
        f"&user_id={quote(str(user['_id']))}"
        f"&email={quote(user['email'])}"
        f"&role={quote(user['role'])}"
        f"&name={quote(user['name'])}"
    )

    return RedirectResponse(url=redirect_url)


# ----- Device Binding with OTP flow -----


@router.post("/device-binding-otp", response_model=SendDeviceBindingOtpResponse)
@limiter.limit("5/hour")
async def send_device_binding_otp(
    request: Request,
    response: Response,
    payload: SendDeviceBindingOtpRequest,
    background_tasks: BackgroundTasks,
):
    """
    Request a device binding OTP when a new device is detected.

    Generates a secure 6-digit OTP, hashes it before storing, and sends it
    via email. Returns the same message whether the email exists or not to
    avoid email enumeration.
    """
    user = await db.users.find_one({"email": payload.email})
    if not user:
        user = await db.users.find_one(
            {"email_normalized": normalize_email(payload.email)}
        )
    if not user:
        return SendDeviceBindingOtpResponse()

    otp = _generate_otp()
    otp_hash = hash_password(otp)
    otp_expiry = _get_otp_expiry()

    # Store OTP for device binding with device_id info
    await db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {
                "device_binding_otp_hash": otp_hash,
                "device_binding_otp_expiry": otp_expiry,
                "device_binding_new_device_id": payload.new_device_id,
                "device_binding_otp_failed_attempts": 0,
            }
        },
    )

    background_tasks.add_task(
        BrevoEmailService.send_device_binding_otp_email,
        payload.email,
        user.get("name", "User"),
        otp,
    )

    logger.info(
        "Device binding OTP sent for email: %s, device: %s",
        payload.email,
        payload.new_device_id,
    )
    return SendDeviceBindingOtpResponse()


@router.post(
    "/verify-device-binding-otp", response_model=VerifyDeviceBindingOtpResponse
)
@limiter.limit("3/minute")  # Per IP: 3 attempts per minute
@limiter.limit("10/hour")  # Per IP: 10 attempts per hour
async def verify_device_binding_otp(
    request: Request,
    response: Response,
    payload: VerifyDeviceBindingOtpRequest,
) -> dict:
    """
    Verify the OTP sent for device binding and bind the new device.

    Returns a generic 400 error for invalid/expired OTP or unknown email to
    prevent enumeration. After 5 failed attempts, the OTP is cleared.

    Rate Limits:
    - 3 attempts per minute per IP
    - 10 attempts per hour per IP
    """
    user = await db.users.find_one({"email": payload.email})
    if not user:
        user = await db.users.find_one(
            {"email_normalized": normalize_email(payload.email)}
        )
    if not user:
        raise HTTPException(status_code=400, detail=GENERIC_OTP_ERROR)

    stored_otp_hash = user.get("device_binding_otp_hash")
    expiry = _normalize_expiry(user.get("device_binding_otp_expiry"))
    failed_attempts = user.get("device_binding_otp_failed_attempts", 0)
    stored_device_id = user.get("device_binding_new_device_id")

    if failed_attempts >= OTP_FAILED_ATTEMPTS_MAX:
        await db.users.update_one(
            {"_id": user["_id"]},
            {
                "$unset": {  # nosec B105 - MongoDB unset operator, not a password
                    "device_binding_otp_hash": 1,
                    "device_binding_otp_expiry": 1,
                    "device_binding_new_device_id": 1,
                    "device_binding_otp_failed_attempts": 1,
                }
            },
        )
        raise HTTPException(status_code=400, detail=GENERIC_OTP_ERROR)

    if expiry is None or expiry < datetime.now(timezone.utc):
        await db.users.update_one(
            {"_id": user["_id"]},
            {"$inc": {"device_binding_otp_failed_attempts": 1}},
        )
        new_attempts = failed_attempts + 1
        if new_attempts >= OTP_FAILED_ATTEMPTS_MAX:
            await db.users.update_one(
                {"_id": user["_id"]},
                {
                    "$unset": {  # nosec B105 - MongoDB unset operator, not a password
                        "device_binding_otp_hash": 1,
                        "device_binding_otp_expiry": 1,
                        "device_binding_new_device_id": 1,
                        "device_binding_otp_failed_attempts": 1,
                    }
                },
            )
        raise HTTPException(status_code=400, detail=GENERIC_OTP_ERROR)

    reason = None
    if not stored_otp_hash:
        reason = "missing_otp_hash"
    elif not verify_password(payload.otp, stored_otp_hash):
        reason = "invalid_otp"
    elif stored_device_id != payload.new_device_id:
        reason = "device_id_mismatch"

    if reason is not None:
        logger.warning(
            "Device binding OTP verification failed for user %s: %s",
            payload.email,
            reason,
        )
        await db.users.update_one(
            {"_id": user["_id"]},
            {"$inc": {"device_binding_otp_failed_attempts": 1}},
        )
        new_attempts = failed_attempts + 1
        if new_attempts >= OTP_FAILED_ATTEMPTS_MAX:
            await db.users.update_one(
                {"_id": user["_id"]},
                {
                    "$unset": {  # nosec B105 - MongoDB unset operator, not a password
                        "device_binding_otp_hash": 1,
                        "device_binding_otp_expiry": 1,
                        "device_binding_new_device_id": 1,
                        "device_binding_otp_failed_attempts": 1,
                    }
                },
            )
        raise HTTPException(status_code=400, detail=GENERIC_OTP_ERROR)

    # Update trusted device ID and clear OTP fields
    await db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {
                "trusted_device_id": payload.new_device_id,
            },
            "$unset": {  # nosec B105 - MongoDB unset operator, not a password
                "device_binding_otp_hash": 1,
                "device_binding_otp_expiry": 1,
                "device_binding_new_device_id": 1,
                "device_binding_otp_failed_attempts": 1,
            },
        },
    )

    logger.info(
        "Device successfully bound for user: %s, device: %s",
        payload.email,
        payload.new_device_id,
    )
    return VerifyDeviceBindingOtpResponse()


# ----- Logout endpoint -----


@router.post("/logout")
async def logout(request: Request):
    """
    Unified logout endpoint for all roles.

    - Clears the active session for everyone.
    - Tracks logout time specifically for students (for device binding cooldown).
    """
    auth_header = request.headers.get("Authorization")
    if not auth_header or not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authorization required")

    try:
        token = auth_header.split(" ")[1]
        decoded = decode_jwt(token)
        user_id = decoded.get("user_id")
        session_id = decoded.get("session_id")

        if not user_id:
            raise HTTPException(
                status_code=401, detail="Invalid token payload: missing user_id"
            )

        try:
            obj_id = ObjectId(user_id)
        except InvalidId:
            raise HTTPException(status_code=401, detail="Invalid user ID format")

    except (jwt.DecodeError, jwt.ExpiredSignatureError) as e:
        raise HTTPException(
            status_code=401, detail=f"Invalid or expired token: {type(e).__name__}"
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Unexpected error during token decode: %s", e)
        raise HTTPException(status_code=401, detail="Invalid token")

    try:
        user = await db.users.find_one(
            {"_id": obj_id},
            {"role": 1, "current_active_session": 1},
        )

        if not user:
            logger.warning("Logout attempted for non-existent user: %s", user_id)
            raise HTTPException(status_code=404, detail="User not found")

        # Revoke refresh tokens whether we have a specific session or not
        revoke_filter = {"user_id": obj_id, "revoked": False}

        if session_id:
            revoke_filter["session_id"] = session_id
        else:
            revoke_filter["session_id"] = {"$exists": False}

        await db.refresh_tokens.update_many(revoke_filter, {"$set": {"revoked": True}})

        update_query = {}

        stored_session = user.get("current_active_session")
        if session_id and stored_session == hash_session_id(session_id):
            update_query["$unset"] = {"current_active_session": 1}
            # A shared browser must not keep receiving this user's pushes. An
            # older session must not remove the current one's subscription.
            await db.push_subscriptions.delete_many({"user_id": obj_id})

        if user.get("role") == "student":
            update_query.setdefault("$set", {})["last_logout_time"] = datetime.now(
                timezone.utc
            )

        if update_query:
            await db.users.update_one({"_id": obj_id}, update_query)

        logger.info("User logged out: %s (Role: %s)", user_id, user.get("role"))
        return {"message": "Logged out successfully"}

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Database error during logout for user %s: %s", user_id, e)
        raise HTTPException(
            status_code=500, detail="Internal server error during logout"
        )
