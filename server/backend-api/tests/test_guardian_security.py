"""Additional security tests for guardian relationships."""

import asyncio

import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.services.guardian_access import (
    list_parent_relationships,
    require_verified_relationship,
)
from app.services.parent_relationship import (
    accept_guardian_invitation,
    issue_guardian_invitation,
)
from app.services.relationship_lifecycle import (
    approve_relationship,
    revoke_relationship,
)

pytest_plugins = ["test_parent_relationships"]

pytestmark = pytest.mark.asyncio


async def pending(db, ctx):
    invitation = await issue_guardian_invitation(
        db,
        staff_id=ctx["staff_id"],
        student_id=ctx["student_id"],
        recipient_email=ctx["parent_email"],
    )

    return await accept_guardian_invitation(
        db,
        parent_id=ctx["parent_id"],
        token=invitation["token"],
    )


async def test_multiple_guardians(db, guardian_context):
    ctx = guardian_context

    first = await pending(db, ctx)

    invitation = await issue_guardian_invitation(
        db,
        staff_id=ctx["staff_id"],
        student_id=ctx["student_id"],
        recipient_email=ctx["other_parent_email"],
    )

    second = await accept_guardian_invitation(
        db,
        parent_id=ctx["other_parent_id"],
        token=invitation["token"],
    )

    for relationship in (first, second):
        await approve_relationship(
            db,
            staff_id=ctx["staff_id"],
            relationship_id=relationship["_id"],
        )

    for parent_id in (
        ctx["parent_id"],
        ctx["other_parent_id"],
    ):
        result = await require_verified_relationship(
            db,
            parent_id=parent_id,
            student_id=ctx["student_id"],
        )

        assert result["status"] == "verified"


async def test_multiple_students(db, guardian_context):
    ctx = guardian_context

    first = await pending(db, ctx)

    user_id = ObjectId()
    student_id = ObjectId()

    await db.users.insert_one(
        {
            "_id": user_id,
            "name": "Second Student",
            "email": f"{user_id}@example.com",
            "role": "student",
            "is_verified": True,
        }
    )

    await db.students.insert_one(
        {
            "_id": student_id,
            "userId": user_id,
            "name": "Second Student",
        }
    )

    await db.institution_memberships.insert_one(
        {
            "user_id": user_id,
            "institution_id": ctx["institution_id"],
            "active": True,
            "permissions": [],
        }
    )

    invitation = await issue_guardian_invitation(
        db,
        staff_id=ctx["staff_id"],
        student_id=student_id,
        recipient_email=ctx["parent_email"],
    )

    second = await accept_guardian_invitation(
        db,
        parent_id=ctx["parent_id"],
        token=invitation["token"],
    )

    for relationship in (first, second):
        await approve_relationship(
            db,
            staff_id=ctx["staff_id"],
            relationship_id=relationship["_id"],
        )

    relationships = await list_parent_relationships(
        db,
        parent_id=ctx["parent_id"],
    )

    assert len(relationships) == 2

    for sid in (ctx["student_id"], student_id):
        result = await require_verified_relationship(
            db,
            parent_id=ctx["parent_id"],
            student_id=sid,
        )

        assert result["status"] == "verified"


async def test_email_case_insensitive_matching(db, guardian_context):
    ctx = guardian_context

    await db.users.update_one(
        {"_id": ctx["other_parent_id"]},
        {"$set": {"email": "different@example.com"}},
    )

    invitation = await issue_guardian_invitation(
        db,
        staff_id=ctx["staff_id"],
        student_id=ctx["student_id"],
        recipient_email=ctx["parent_email"].upper(),
    )

    with pytest.raises(HTTPException) as exc:
        await accept_guardian_invitation(
            db,
            parent_id=ctx["other_parent_id"],
            token=invitation["token"],
        )

    assert exc.value.status_code == 400

    result = await accept_guardian_invitation(
        db,
        parent_id=ctx["parent_id"],
        token=invitation["token"],
    )

    assert result["parent_id"] == ctx["parent_id"]


async def test_preexisting_mixed_case_guardian_invitation_still_accepts(
    db, guardian_context
):
    from datetime import datetime, timedelta, timezone
    from app.services.parent_relationship import hash_guardian_token

    ctx = guardian_context
    token = "preexisting-guardian-token-1234567890"
    now = datetime.now(timezone.utc)

    await db.guardian_invitations.insert_one(
        {
            "_id": ObjectId(),
            "token_hash": hash_guardian_token(token),
            "student_id": ctx["student_id"],
            "institution_id": ctx["institution_id"],
            "recipient_email": ctx["parent_email"].upper(),
            "issued_by": ctx["staff_id"],
            "created_at": now,
            "expires_at": now + timedelta(hours=24),
            "used_at": None,
        }
    )

    with pytest.raises(HTTPException) as exc:
        await accept_guardian_invitation(
            db, parent_id=ctx["other_parent_id"], token=token
        )
    assert exc.value.status_code == 400

    accepted = await accept_guardian_invitation(
        db, parent_id=ctx["parent_id"], token=token
    )
    assert accepted["parent_id"] == ctx["parent_id"]
    assert accepted["status"] == "pending"


async def test_student_transfer(db, guardian_context):
    ctx = guardian_context

    relationship = await pending(db, ctx)

    await approve_relationship(
        db,
        staff_id=ctx["staff_id"],
        relationship_id=relationship["_id"],
    )

    await db.institution_memberships.update_one(
        {"user_id": ctx["student_user_id"]},
        {"$set": {"institution_id": ctx["other_institution_id"]}},
    )

    with pytest.raises(HTTPException) as exc:
        await require_verified_relationship(
            db,
            parent_id=ctx["parent_id"],
            student_id=ctx["student_id"],
        )

    assert exc.value.status_code == 404


async def test_staff_permission_removed(db, guardian_context):
    ctx = guardian_context

    relationship = await pending(db, ctx)

    await db.institution_memberships.update_one(
        {"user_id": ctx["staff_id"]},
        {"$set": {"permissions": []}},
    )

    with pytest.raises(HTTPException) as exc:
        await approve_relationship(
            db,
            staff_id=ctx["staff_id"],
            relationship_id=relationship["_id"],
        )

    assert exc.value.status_code == 403


async def test_cross_institution_revoke(db, guardian_context):
    ctx = guardian_context

    relationship = await pending(db, ctx)

    with pytest.raises(HTTPException) as exc:
        await revoke_relationship(
            db,
            staff_id=ctx["other_staff_id"],
            relationship_id=relationship["_id"],
            reason="Unauthorized attempt",
        )

    assert exc.value.status_code == 404

    stored = await db.parent_relationships.find_one({"_id": relationship["_id"]})

    assert stored["status"] == "pending"


async def test_revoked_cannot_be_approved(db, guardian_context):
    ctx = guardian_context

    relationship = await pending(db, ctx)

    await revoke_relationship(
        db,
        staff_id=ctx["staff_id"],
        relationship_id=relationship["_id"],
        reason="Guardian access withdrawn",
    )

    with pytest.raises(HTTPException) as exc:
        await approve_relationship(
            db,
            staff_id=ctx["staff_id"],
            relationship_id=relationship["_id"],
        )

    assert exc.value.status_code == 409


async def test_concurrent_distinct_invitations(db, guardian_context):
    ctx = guardian_context

    invitations = []

    for _ in range(2):
        invitation = await issue_guardian_invitation(
            db,
            staff_id=ctx["staff_id"],
            student_id=ctx["student_id"],
            recipient_email=ctx["parent_email"],
        )

        invitations.append(invitation)

    results = await asyncio.gather(
        *[
            accept_guardian_invitation(
                db,
                parent_id=ctx["parent_id"],
                token=invitation["token"],
            )
            for invitation in invitations
        ],
        return_exceptions=True,
    )

    successes = [result for result in results if isinstance(result, dict)]

    failures = [result for result in results if isinstance(result, HTTPException)]

    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0].status_code == 409

    assert (
        await db.parent_relationships.count_documents(
            {
                "parent_id": ctx["parent_id"],
                "student_id": ctx["student_id"],
            }
        )
        == 1
    )

    assert (
        await db.guardian_invitations.count_documents(
            {
                "student_id": ctx["student_id"],
                "used_at": {"$ne": None},
            }
        )
        == 1
    )
