"""Trusted institution authorization for guardian relationships."""

import re

from bson import ObjectId
from fastapi import HTTPException

GUARDIAN_MANAGE_PERMISSION = "guardian_relationships:manage"
GUARDIAN_STAFF_ROLES = ("teacher", "admin")


def normalize_email(email: str) -> str:
    """Normalize emails for case-insensitive matching."""
    return email.strip().lower()


def email_match_query(email: str) -> dict:
    """Build an exact case-insensitive MongoDB query for an email address."""
    return {
        "$regex": f"^{re.escape(normalize_email(email))}$",
        "$options": "i",
    }


async def require_verified_user(db, user_id, role, *, session=None):
    """Validate the current account using trusted database records."""

    if not ObjectId.is_valid(user_id):
        raise HTTPException(
            status_code=401,
            detail="Invalid account",
        )

    user = await db.users.find_one(
        {"_id": ObjectId(user_id)},
        session=session,
    )

    if not user:
        raise HTTPException(
            status_code=401,
            detail="Invalid account",
        )

    allowed_roles = (role,) if isinstance(role, str) else tuple(role)

    if user.get("role") not in allowed_roles or user.get("is_verified") is not True:
        raise HTTPException(
            status_code=403,
            detail="Access denied",
        )

    return user


async def require_institution_membership(db, user_id, *, session=None):
    """Require an active, server-managed institution membership."""

    membership = await db.institution_memberships.find_one(
        {
            "user_id": ObjectId(user_id),
            "active": True,
        },
        session=session,
    )

    if not membership or not isinstance(membership.get("institution_id"), ObjectId):
        raise HTTPException(
            status_code=403,
            detail="Access denied",
        )

    return membership


async def require_guardian_staff(db, user_id, *, session=None):
    """Require an authorized teacher or admin to manage guardian links."""

    user = await require_verified_user(
        db, user_id, GUARDIAN_STAFF_ROLES, session=session
    )

    membership = await require_institution_membership(db, user["_id"], session=session)

    permissions = membership.get("permissions", [])

    if (
        not isinstance(permissions, list)
        or GUARDIAN_MANAGE_PERMISSION not in permissions
    ):
        raise HTTPException(
            status_code=403,
            detail="Access denied",
        )

    return membership


async def require_student_institution(db, student_id, institution_id, *, session=None):
    """Require an existing student in the authorized institution."""

    if not ObjectId.is_valid(student_id):
        raise HTTPException(
            status_code=404,
            detail="Student not found",
        )

    student = await db.students.find_one(
        {"_id": ObjectId(student_id)},
        session=session,
    )

    if student:
        user_id = student.get("userId")

        if isinstance(user_id, ObjectId):
            membership = await db.institution_memberships.find_one(
                {
                    "user_id": user_id,
                    "institution_id": institution_id,
                    "active": True,
                },
                session=session,
            )

            user = await db.users.find_one(
                {"_id": user_id, "role": "student"},
                session=session,
            )

            if membership and user:
                return student

    raise HTTPException(
        status_code=404,
        detail="Student not found",
    )
