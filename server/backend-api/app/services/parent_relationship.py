"""Secure parent-student relationship management."""

import secrets
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.db.indexes import ensure_parent_relationship_indexes
from app.services.institution_access import (
    email_match_query,
    normalize_email,
    require_guardian_staff,
    require_student_institution,
    require_verified_user,
)
from app.services.parent_invitation import hash_invitation_token


def hash_guardian_token(token: str) -> str:
    """Store only the hash of an invitation token."""
    return hash_invitation_token(token)


async def write_relationship_audit(
    db,
    *,
    action,
    actor_id,
    institution_id,
    student_id,
    relationship_id=None,
    invitation_id=None,
    session=None,
):
    """Record an auditable guardian relationship event."""

    await db.relationship_audit.insert_one(
        {
            "action": action,
            "actor_id": actor_id,
            "institution_id": institution_id,
            "student_id": student_id,
            "relationship_id": relationship_id,
            "invitation_id": invitation_id,
            "created_at": datetime.now(timezone.utc),
        },
        session=session,
    )


async def issue_guardian_invitation(
    db,
    *,
    staff_id,
    student_id,
    recipient_email,
    expires_in_hours=24,
):
    """Issue a student-specific invitation."""

    if not 1 <= expires_in_hours <= 168:
        raise HTTPException(
            status_code=400,
            detail="Invalid invitation lifetime",
        )

    await ensure_parent_relationship_indexes(db)

    token = secrets.token_urlsafe(32)
    token_hash = hash_guardian_token(token)

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(hours=expires_in_hours)

    invitation_id = ObjectId()

    async def transaction(session):
        membership = await require_guardian_staff(
            db,
            staff_id,
            session=session,
        )

        institution_id = membership["institution_id"]

        student = await require_student_institution(
            db,
            student_id,
            institution_id,
            session=session,
        )

        await db.guardian_invitations.insert_one(
            {
                "_id": invitation_id,
                "token_hash": token_hash,
                "student_id": student["_id"],
                "institution_id": institution_id,
                "recipient_email": normalize_email(recipient_email),
                "issued_by": ObjectId(staff_id),
                "created_at": now,
                "expires_at": expires_at,
                "used_at": None,
            },
            session=session,
        )

        await write_relationship_audit(
            db,
            action="invitation_issued",
            actor_id=ObjectId(staff_id),
            institution_id=institution_id,
            student_id=student["_id"],
            invitation_id=invitation_id,
            session=session,
        )

    async with await db.client.start_session() as session:
        await session.with_transaction(transaction)

    return {
        "token": token,
        "expires_at": expires_at,
    }


async def accept_guardian_invitation(
    db,
    *,
    parent_id,
    token,
):
    """Accept an invitation and create a pending relationship."""

    await ensure_parent_relationship_indexes(db)

    token_hash = hash_guardian_token(token)
    relationship_id = ObjectId()

    async def transaction(session):
        now = datetime.now(timezone.utc)

        parent = await require_verified_user(
            db,
            parent_id,
            "parent",
            session=session,
        )

        invitation = await db.guardian_invitations.find_one_and_update(
            {
                "token_hash": token_hash,
                "recipient_email": email_match_query(parent["email"]),
                "used_at": None,
                "expires_at": {"$gt": now},
            },
            {
                "$set": {
                    "used_at": now,
                    "accepted_by": parent["_id"],
                }
            },
            return_document=ReturnDocument.AFTER,
            session=session,
        )

        if not invitation or (
            invitation.get("student_id") is None
            or invitation.get("institution_id") is None
        ):
            raise HTTPException(
                status_code=400,
                detail="Invalid or expired invitation",
            )

        student = await require_student_institution(
            db,
            invitation["student_id"],
            invitation["institution_id"],
            session=session,
        )

        relationship = {
            "_id": relationship_id,
            "parent_id": parent["_id"],
            "student_id": student["_id"],
            "institution_id": invitation["institution_id"],
            "invitation_id": invitation["_id"],
            "issued_by": invitation["issued_by"],
            "status": "pending",
            "created_at": now,
            "verified_at": None,
            "verified_by": None,
            "revoked_at": None,
            "revoked_by": None,
        }

        await db.parent_relationships.insert_one(
            relationship,
            session=session,
        )

        await write_relationship_audit(
            db,
            action="invitation_accepted",
            actor_id=parent["_id"],
            institution_id=invitation["institution_id"],
            student_id=student["_id"],
            relationship_id=relationship_id,
            invitation_id=invitation["_id"],
            session=session,
        )

        return relationship

    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(transaction)

    except DuplicateKeyError as exc:
        raise HTTPException(
            status_code=409,
            detail="Relationship already exists",
        ) from exc
