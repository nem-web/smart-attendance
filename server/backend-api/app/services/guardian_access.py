"""Read and enforce verified guardian relationships."""

from bson import ObjectId
from fastapi import HTTPException

from app.services.institution_access import (
    require_student_institution,
    require_verified_user,
)


async def require_verified_relationship(
    db,
    *,
    parent_id,
    student_id,
    session=None,
):
    """Require a currently verified parent-student relationship."""

    parent = await require_verified_user(
        db,
        parent_id,
        "parent",
        session=session,
    )

    if not ObjectId.is_valid(student_id):
        raise HTTPException(
            status_code=404,
            detail="Student not found",
        )

    relationship = await db.parent_relationships.find_one(
        {
            "parent_id": parent["_id"],
            "student_id": ObjectId(student_id),
            "status": "verified",
        },
        session=session,
    )

    if not relationship:
        raise HTTPException(
            status_code=404,
            detail="Student not found",
        )

    await require_student_institution(
        db,
        relationship["student_id"],
        relationship["institution_id"],
        session=session,
    )

    return relationship


async def list_parent_relationships(
    db,
    *,
    parent_id,
):
    """Return only relationships owned by the current parent."""

    parent = await require_verified_user(
        db,
        parent_id,
        "parent",
    )

    cursor = db.parent_relationships.find(
        {
            "parent_id": parent["_id"],
        }
    ).sort("created_at", -1)

    relationships = []

    async for relationship in cursor:
        relationships.append(
            {
                "id": str(relationship["_id"]),
                "parent_id": str(relationship["parent_id"]),
                "student_id": str(relationship["student_id"]),
                "institution_id": str(relationship["institution_id"]),
                "status": relationship["status"],
                "created_at": relationship["created_at"],
                "verified_at": relationship.get("verified_at"),
                "revoked_at": relationship.get("revoked_at"),
            }
        )

    return relationships
