"""Unified single-use parent/guardian invitations stored in guardian_invitations."""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from pymongo import ReturnDocument

from app.services.institution_access import normalize_email


def hash_invitation_token(token: str) -> str:
    """Hash invitation tokens before storing them."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def create_parent_invitation(
    db,
    email: str,
    expires_in_hours: int = 24,
    *,
    student_id=None,
    institution_id=None,
    issued_by=None,
) -> str:
    """Create a hashed, expiring invitation in the unified guardian_invitations store.

    Prefer `issue_guardian_invitation` (POST /api/parent-relationships/invitations)
    for teacher/admin-issued student-scoped invitations.
    """
    if expires_in_hours <= 0:
        raise ValueError("Invitation lifetime must be positive")

    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    invitation_id = ObjectId()
    normalized_email = normalize_email(email)

    document = {
        "_id": invitation_id,
        "token_hash": hash_invitation_token(token),
        "recipient_email": normalized_email,
        "student_id": ObjectId(student_id) if student_id is not None else None,
        "institution_id": (
            ObjectId(institution_id) if institution_id is not None else None
        ),
        "issued_by": ObjectId(issued_by) if issued_by is not None else None,
        "created_at": now,
        "expires_at": now + timedelta(hours=expires_in_hours),
        "used_at": None,
    }

    await db.guardian_invitations.insert_one(document)

    await db.relationship_audit.insert_one(
        {
            "action": "invitation_issued",
            "actor_id": document["issued_by"],
            "institution_id": document["institution_id"],
            "student_id": document["student_id"],
            "relationship_id": None,
            "invitation_id": invitation_id,
            "created_at": now,
        }
    )

    return token


async def consume_registration_invitation(
    db,
    token: str,
    email: str,
    *,
    user_id=None,
    session=None,
) -> dict | None:
    """Atomically consume a valid invitation during parent registration.

    Writes an audit event without plaintext tokens. When the invitation is
    scoped to a student and institution, callers can create a pending
    (unverified) relationship inside the same transaction.
    """
    now = datetime.now(timezone.utc)
    update_fields = {"used_at": now}
    if user_id is not None:
        update_fields["registered_by"] = user_id

    invitation = await db.guardian_invitations.find_one_and_update(
        {
            "token_hash": hash_invitation_token(token),
            "recipient_email": normalize_email(email),
            "expires_at": {"$gt": now},
            "used_at": None,
        },
        {"$set": update_fields},
        return_document=ReturnDocument.AFTER,
        session=session,
    )

    return invitation


async def consume_parent_invitation(
    db, token: str, email: str, *, session=None, actor_id=None
) -> bool:
    """Atomically consume a valid invitation for its intended recipient."""
    invitation = await consume_registration_invitation(
        db, token, email, user_id=actor_id, session=session
    )
    if not invitation:
        return False

    await db.relationship_audit.insert_one(
        {
            "action": "invitation_consumed_registration",
            "actor_id": actor_id,
            "institution_id": invitation.get("institution_id"),
            "student_id": invitation.get("student_id"),
            "relationship_id": None,
            "invitation_id": invitation["_id"],
            "created_at": invitation["used_at"],
        },
        session=session,
    )
    return True
