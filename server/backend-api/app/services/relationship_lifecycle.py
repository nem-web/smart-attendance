"""Approval and revocation of guardian relationships."""

from datetime import datetime, timezone

from bson import ObjectId
from fastapi import HTTPException
from pymongo import ReturnDocument

from app.db.indexes import ensure_parent_relationship_indexes
from app.services.institution_access import (
    require_guardian_staff,
    require_student_institution,
    require_verified_user,
)
from app.services.parent_relationship import write_relationship_audit


async def approve_relationship(
    db,
    *,
    staff_id,
    relationship_id,
):
    """Approve a pending guardian relationship."""

    if not ObjectId.is_valid(relationship_id):
        raise HTTPException(
            status_code=404,
            detail="Relationship not found",
        )

    await ensure_parent_relationship_indexes(db)

    async def transaction(session):
        membership = await require_guardian_staff(db, staff_id, session=session)

        institution_id = membership["institution_id"]

        relationship = await db.parent_relationships.find_one(
            {
                "_id": ObjectId(relationship_id),
                "institution_id": institution_id,
            },
            session=session,
        )

        if not relationship:
            raise HTTPException(
                status_code=404,
                detail="Relationship not found",
            )

        if relationship["status"] != "pending":
            raise HTTPException(
                status_code=409,
                detail="Relationship is not pending",
            )

        await require_student_institution(
            db,
            relationship["student_id"],
            institution_id,
            session=session,
        )

        await require_verified_user(
            db,
            relationship["parent_id"],
            "parent",
            session=session,
        )

        updated = await db.parent_relationships.find_one_and_update(
            {
                "_id": relationship["_id"],
                "institution_id": institution_id,
                "status": "pending",
            },
            {
                "$set": {
                    "status": "verified",
                    "verified_at": datetime.now(timezone.utc),
                    "verified_by": ObjectId(staff_id),
                }
            },
            return_document=ReturnDocument.AFTER,
            session=session,
        )

        if not updated:
            raise HTTPException(
                status_code=409,
                detail="Relationship status changed",
            )

        await write_relationship_audit(
            db,
            action="relationship_approved",
            actor_id=ObjectId(staff_id),
            institution_id=institution_id,
            student_id=relationship["student_id"],
            relationship_id=relationship["_id"],
            invitation_id=relationship["invitation_id"],
            session=session,
        )

        return updated

    async with await db.client.start_session() as session:
        return await session.with_transaction(transaction)


async def revoke_relationship(
    db,
    *,
    staff_id,
    relationship_id,
    reason,
):
    """Revoke a pending or verified guardian relationship."""

    if not ObjectId.is_valid(relationship_id):
        raise HTTPException(
            status_code=404,
            detail="Relationship not found",
        )

    reason = reason.strip()

    if not reason or len(reason) > 500:
        raise HTTPException(
            status_code=400,
            detail="Invalid revocation reason",
        )

    await ensure_parent_relationship_indexes(db)

    async def transaction(session):
        membership = await require_guardian_staff(db, staff_id, session=session)

        institution_id = membership["institution_id"]

        relationship = await db.parent_relationships.find_one(
            {
                "_id": ObjectId(relationship_id),
                "institution_id": institution_id,
            },
            session=session,
        )

        if not relationship:
            raise HTTPException(
                status_code=404,
                detail="Relationship not found",
            )

        if relationship["status"] not in ("pending", "verified"):
            raise HTTPException(
                status_code=409,
                detail="Relationship cannot be revoked",
            )

        now = datetime.now(timezone.utc)

        updated = await db.parent_relationships.find_one_and_update(
            {
                "_id": relationship["_id"],
                "institution_id": institution_id,
                "status": {"$in": ["pending", "verified"]},
            },
            {
                "$set": {
                    "status": "revoked",
                    "revoked_at": now,
                    "revoked_by": ObjectId(staff_id),
                    "revocation_reason": reason,
                }
            },
            return_document=ReturnDocument.AFTER,
            session=session,
        )

        if not updated:
            raise HTTPException(
                status_code=409,
                detail="Relationship status changed",
            )

        await db.relationship_audit.insert_one(
            {
                "action": "relationship_revoked",
                "actor_id": ObjectId(staff_id),
                "institution_id": institution_id,
                "student_id": relationship["student_id"],
                "relationship_id": relationship["_id"],
                "invitation_id": relationship["invitation_id"],
                "reason": reason,
                "created_at": now,
            },
            session=session,
        )

        return updated

    async with await db.client.start_session() as session:
        return await session.with_transaction(transaction)
