import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import structlog
from bson import ObjectId
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from webauthn import options_to_json
from webauthn.helpers import (
    parse_authentication_credential_json,
    parse_registration_credential_json,
)

from app.core.security import get_current_user
from app.db.mongo import db
from app.services.attendance_device_service import (
    AttendanceDeviceConflict,
    RecoveryVerificationRequired,
    enroll_or_replace,
    get_active_credential,
    get_status,
    revoke_active,
)
from app.services.brevo_email_service import BrevoEmailService
from app.services.webauthn_service import (
    generate_auth_options,
    generate_reg_options,
    get_rp_id,
    verify_auth_response,
    verify_reg_response,
)

logger = structlog.get_logger()

router = APIRouter(prefix="/webauthn", tags=["WebAuthn"])

RECOVERY_OTP_TTL_MINUTES = 10
RECOVERY_OTP_MAX_ATTEMPTS = 5


def _otp_hash(user_id, otp):
    return hashlib.sha256(f"{user_id}:attendance-device:{otp}".encode()).hexdigest()


def _serialize(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _serialize(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_serialize(item) for item in value]
    return value


async def _load_user(current_user):
    user_doc = await db.users.find_one({"_id": ObjectId(current_user["id"])})
    if not user_doc:
        raise HTTPException(status_code=404, detail="User not found")
    return user_doc


async def _check_recovery_otp(user_doc, otp):
    """Validate (but do not consume) the replacement/revocation OTP."""
    if not otp:
        return False
    stored = user_doc.get("attendance_device_recovery_otp_hash")
    expires_at = user_doc.get("attendance_device_recovery_otp_expires_at")
    attempts = user_doc.get("attendance_device_recovery_otp_attempts", 0)
    if not stored or not expires_at:
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) > expires_at or attempts >= RECOVERY_OTP_MAX_ATTEMPTS:
        return False
    if hmac.compare_digest(stored, _otp_hash(str(user_doc["_id"]), otp)):
        return True
    await db.users.update_one(
        {"_id": user_doc["_id"]},
        {"$inc": {"attendance_device_recovery_otp_attempts": 1}},
    )
    return False


async def _consume_recovery_otp(user_doc):
    await db.users.update_one(
        {"_id": user_doc["_id"]},
        {
            "$unset": {
                "attendance_device_recovery_otp_hash": "",
                "attendance_device_recovery_otp_expires_at": "",
                "attendance_device_recovery_otp_attempts": "",
            }
        },
    )


@router.get("/device/status")
async def device_status(current_user: dict = Depends(get_current_user)):
    user_doc = await _load_user(current_user)
    return _serialize(await get_status(db, user_doc["_id"], user_doc))


@router.post("/device/recovery-otp")
async def request_recovery_otp(current_user: dict = Depends(get_current_user)):
    """Email a one-time code authorizing replacement/revocation."""
    user_doc = await _load_user(current_user)
    if not user_doc.get("email"):
        raise HTTPException(status_code=400, detail="No email on file for recovery")
    otp = f"{secrets.randbelow(1_000_000):06d}"
    await db.users.update_one(
        {"_id": user_doc["_id"]},
        {
            "$set": {
                "attendance_device_recovery_otp_hash": _otp_hash(
                    str(user_doc["_id"]), otp
                ),
                "attendance_device_recovery_otp_expires_at": datetime.now(
                    timezone.utc
                )
                + timedelta(minutes=RECOVERY_OTP_TTL_MINUTES),
                "attendance_device_recovery_otp_attempts": 0,
            }
        },
    )
    sent = await BrevoEmailService.send_device_binding_otp_email(
        email=user_doc["email"],
        name=user_doc.get("full_name") or user_doc.get("name") or "Student",
        otp=otp,
    )
    if not sent:
        await _consume_recovery_otp(user_doc)
        raise HTTPException(status_code=502, detail="Could not send recovery code")
    return {
        "status": "sent",
        "expires_in_minutes": RECOVERY_OTP_TTL_MINUTES,
    }


@router.post("/device/revoke")
async def revoke_device(
    body: dict = Body(...), current_user: dict = Depends(get_current_user)
):
    user_doc = await _load_user(current_user)
    recovery_verified = await _check_recovery_otp(user_doc, body.get("recovery_otp"))
    try:
        status = await revoke_active(
            db, user_doc, recovery_verified=recovery_verified
        )
    except RecoveryVerificationRequired as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except AttendanceDeviceConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if recovery_verified:
        await _consume_recovery_otp(user_doc)
    return _serialize(status)


@router.post("/register/options")
async def register_options(
    request: Request,
    body: dict = Body(default={}),
    current_user: dict = Depends(get_current_user),
):
    origin = request.headers.get("origin")
    rp_id = get_rp_id(origin)
    rp_name = "Smart Attendance"
    try:
        user_doc = await _load_user(current_user)
        if user_doc.get("role") == "student" and not user_doc.get("is_verified"):
            raise HTTPException(
                status_code=403,
                detail="Verify your account before enrolling an attendance device",
            )
        # Adopt/report legacy state, then enforce one active device.
        status = await get_status(db, user_doc["_id"], user_doc)
        if status["has_active_device"] and not (body or {}).get("replacement"):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "attendance_device_already_active",
                    "message": "An active attendance device already exists. "
                    "Use the recovery-verified replacement flow.",
                    "credential_fingerprint": status["credential_fingerprint"],
                },
            )
        options = await generate_reg_options(user_doc, rp_id, rp_name)
        return Response(content=options_to_json(options), media_type="application/json")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("webauthn.register_options.failed", error=str(e))
        raise HTTPException(status_code=500, detail="Registration options failed")


@router.post("/register/verify")
async def register_verify(
    request: Request,
    body: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    origin = request.headers.get("origin")
    rp_id = get_rp_id(origin)
    # Accept both the legacy bare credential and {credential, recovery_otp}.
    credential_json = body.get("credential") if isinstance(body, dict) else None
    if credential_json is None:
        credential_json = body
    recovery_otp = body.get("recovery_otp") if isinstance(body, dict) else None
    try:
        user_doc = await _load_user(current_user)
        if user_doc.get("role") == "student" and not user_doc.get("is_verified"):
            raise HTTPException(
                status_code=403,
                detail="Verify your account before enrolling an attendance device",
            )
        await get_status(db, user_doc["_id"], user_doc)  # adopt legacy state
        active = await get_active_credential(db, user_doc["_id"])
        recovery_verified = await _check_recovery_otp(user_doc, recovery_otp)
        if active is not None and not recovery_verified:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "attendance_device_replacement_requires_recovery",
                    "message": "Replacement requires the emailed recovery code.",
                },
            )
        pre_existing_ids = {
            cred.get("credential_id")
            for cred in user_doc.get("webauthn_credentials", [])
        }
        credential = parse_registration_credential_json(credential_json)
        result = await verify_reg_response(user_doc, credential, origin, rp_id)
        credential_id = result["credential_id"]
        refreshed = await _load_user(current_user)
        embedded = next(
            (
                cred
                for cred in refreshed.get("webauthn_credentials", [])
                if cred.get("credential_id") == credential_id
            ),
            None,
        )
        if embedded is None:
            raise HTTPException(status_code=500, detail="Credential was not saved")
        

        def _unb64(value):
            return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)
        verification = SimpleNamespace(
            credential_id=_unb64(credential_id),
            credential_public_key=_unb64(embedded["public_key"]),
            sign_count=embedded.get("sign_count", 0),
        )
        try:
            status = await enroll_or_replace(
                db,
                refreshed,
                verification,
                recovery_verified=recovery_verified,
            )
        except (AttendanceDeviceConflict, RecoveryVerificationRequired) as exc:
            # Roll back the embedded copy verify_reg_response just added so
            # a rejected credential can never authenticate.
            if credential_id not in pre_existing_ids:
                await db.users.update_one(
                    {"_id": user_doc["_id"]},
                    {"$pull": {"webauthn_credentials": 
                               {"credential_id": credential_id}}},
                )
            code = 409 if isinstance(exc, AttendanceDeviceConflict) else 403
            raise HTTPException(status_code=code, detail=str(exc))
        if recovery_verified:
            await _consume_recovery_otp(user_doc)
        # Never return credential material after registration.
        return {
            "status": "verified",
            "device": _serialize(status),
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("webauthn.register_verify.failed", error=str(e))
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/authenticate/options")
async def authenticate_options(
    request: Request, current_user: dict = Depends(get_current_user)
):
    origin = request.headers.get("origin")
    rp_id = get_rp_id(origin)
    try:
        user_doc = await _load_user(current_user)
        await get_status(db, user_doc["_id"], user_doc)
        user_doc = await _load_user(current_user)
        # Only the active credential may be offered for assertion.
        user_doc = {
            **user_doc,
            "webauthn_credentials": [
                cred
                for cred in user_doc.get("webauthn_credentials", [])
                if cred.get("status") not in ("revoked", "pending")
            ],
        }
        options = await generate_auth_options(user_doc, rp_id)
        return Response(content=options_to_json(options), media_type="application/json")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("webauthn.authenticate_options.failed", error=str(e))
        raise HTTPException(status_code=500, detail="Authentication options failed")


@router.post("/authenticate/verify")
async def authenticate_verify(
    request: Request,
    body: dict = Body(...),
    current_user: dict = Depends(get_current_user),
):
    origin = request.headers.get("origin")
    rp_id = get_rp_id(origin)
    try:
        user_doc = await _load_user(current_user)
        await get_status(db, user_doc["_id"], user_doc)
        user_doc = await _load_user(current_user)
        credential_id = body.get("id") if isinstance(body, dict) else None
        embedded = next(
            (
                cred
                for cred in user_doc.get("webauthn_credentials", [])
                if cred.get("credential_id") == credential_id
            ),
            None,
        )
        if embedded is not None and embedded.get("status") in ("revoked", "pending"):
            raise HTTPException(
                status_code=403, detail="This attendance device has been revoked"
            )
        credential = parse_authentication_credential_json(body)
        await verify_auth_response(user_doc, credential, origin, rp_id)
        return {"status": "success"}
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("webauthn.authenticate_verify.failed", error=str(e))
        raise HTTPException(status_code=400, detail=str(e))
