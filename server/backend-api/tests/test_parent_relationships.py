"""Integration tests for secure guardian relationships."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from bson import ObjectId
from fastapi import HTTPException

from app.db.indexes import ensure_parent_relationship_indexes
from app.services.guardian_access import (
    list_parent_relationships,
    require_verified_relationship,
)
from app.services.institution_access import GUARDIAN_MANAGE_PERMISSION
from app.services.parent_relationship import (
    accept_guardian_invitation,
    hash_guardian_token,
    issue_guardian_invitation,
)
from app.services.relationship_lifecycle import (
    approve_relationship,
    revoke_relationship,
)

pytestmark = pytest.mark.asyncio


async def create_user(db, role, verified=True):
    user_id = ObjectId()

    email = f"{user_id}@example.com"

    await db.users.insert_one(
        {
            "_id": user_id,
            "name": f"Test {role}",
            "email": email,
            "role": role,
            "is_verified": verified,
        }
    )

    return user_id, email


async def create_membership(
    db,
    user_id,
    institution_id,
    guardian_manager=False,
):
    permissions = []

    if guardian_manager:
        permissions.append(GUARDIAN_MANAGE_PERMISSION)

    await db.institution_memberships.insert_one(
        {
            "user_id": user_id,
            "institution_id": institution_id,
            "active": True,
            "permissions": permissions,
        }
    )


@pytest_asyncio.fixture
async def guardian_context(db):
    await ensure_parent_relationship_indexes(db)

    institution_id = ObjectId()
    other_institution_id = ObjectId()

    staff_id, _ = await create_user(db, "teacher")

    await create_membership(
        db,
        staff_id,
        institution_id,
        guardian_manager=True,
    )

    ordinary_teacher_id, _ = await create_user(db, "teacher")

    await create_membership(
        db,
        ordinary_teacher_id,
        institution_id,
    )

    other_staff_id, _ = await create_user(db, "teacher")

    await create_membership(
        db,
        other_staff_id,
        other_institution_id,
        guardian_manager=True,
    )

    student_user_id, _ = await create_user(db, "student")

    await create_membership(
        db,
        student_user_id,
        institution_id,
    )

    student_id = ObjectId()

    await db.students.insert_one(
        {
            "_id": student_id,
            "userId": student_user_id,
            "name": "Test Student",
        }
    )

    parent_id, parent_email = await create_user(db, "parent")

    other_parent_id, other_parent_email = await create_user(db, "parent")

    return {
        "staff_id": staff_id,
        "ordinary_teacher_id": ordinary_teacher_id,
        "other_staff_id": other_staff_id,
        "student_id": student_id,
        "student_user_id": student_user_id,
        "parent_id": parent_id,
        "parent_email": parent_email,
        "other_parent_id": other_parent_id,
        "other_parent_email": other_parent_email,
        "institution_id": institution_id,
        "other_institution_id": other_institution_id,
    }


async def issue_invitation(db, ctx):
    return await issue_guardian_invitation(
        db,
        staff_id=ctx["staff_id"],
        student_id=ctx["student_id"],
        recipient_email=ctx["parent_email"],
    )


async def create_pending_relationship(db, ctx):
    invitation = await issue_invitation(db, ctx)

    return await accept_guardian_invitation(
        db,
        parent_id=ctx["parent_id"],
        token=invitation["token"],
    )


async def test_authorized_invitation_issuance(db, guardian_context):
    ctx = guardian_context

    invitation = await issue_invitation(db, ctx)

    stored = await db.guardian_invitations.find_one(
        {"token_hash": hash_guardian_token(invitation["token"])}
    )

    assert stored is not None
    assert stored["student_id"] == ctx["student_id"]
    assert stored["institution_id"] == ctx["institution_id"]
    assert stored["used_at"] is None
    assert "token" not in stored


async def test_ordinary_teacher_cannot_issue(db, guardian_context):
    ctx = guardian_context

    with pytest.raises(HTTPException) as exc:
        await issue_guardian_invitation(
            db,
            staff_id=ctx["ordinary_teacher_id"],
            student_id=ctx["student_id"],
            recipient_email=ctx["parent_email"],
        )

    assert exc.value.status_code == 403


async def test_cross_institution_invitation_denied(db, guardian_context):
    ctx = guardian_context

    with pytest.raises(HTTPException) as exc:
        await issue_guardian_invitation(
            db,
            staff_id=ctx["other_staff_id"],
            student_id=ctx["student_id"],
            recipient_email=ctx["parent_email"],
        )

    assert exc.value.status_code == 404


async def test_acceptance_creates_pending_relationship(db, guardian_context):
    ctx = guardian_context

    relationship = await create_pending_relationship(db, ctx)

    assert relationship["status"] == "pending"
    assert relationship["parent_id"] == ctx["parent_id"]
    assert relationship["student_id"] == ctx["student_id"]
    assert relationship["verified_at"] is None


async def test_wrong_parent_cannot_accept(db, guardian_context):
    ctx = guardian_context

    invitation = await issue_invitation(db, ctx)

    with pytest.raises(HTTPException) as exc:
        await accept_guardian_invitation(
            db,
            parent_id=ctx["other_parent_id"],
            token=invitation["token"],
        )

    assert exc.value.status_code == 400

    stored = await db.guardian_invitations.find_one(
        {"token_hash": hash_guardian_token(invitation["token"])}
    )

    assert stored["used_at"] is None


async def test_expired_invitation_rejected(db, guardian_context):
    ctx = guardian_context

    invitation = await issue_invitation(db, ctx)

    await db.guardian_invitations.update_one(
        {"token_hash": hash_guardian_token(invitation["token"])},
        {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(hours=1)}},
    )

    with pytest.raises(HTTPException) as exc:
        await accept_guardian_invitation(
            db,
            parent_id=ctx["parent_id"],
            token=invitation["token"],
        )

    assert exc.value.status_code == 400


async def test_invitation_cannot_be_reused(db, guardian_context):
    ctx = guardian_context

    invitation = await issue_invitation(db, ctx)

    await accept_guardian_invitation(
        db,
        parent_id=ctx["parent_id"],
        token=invitation["token"],
    )

    with pytest.raises(HTTPException) as exc:
        await accept_guardian_invitation(
            db,
            parent_id=ctx["parent_id"],
            token=invitation["token"],
        )

    assert exc.value.status_code == 400


async def test_pending_relationship_denies_access(db, guardian_context):
    ctx = guardian_context

    await create_pending_relationship(db, ctx)

    with pytest.raises(HTTPException) as exc:
        await require_verified_relationship(
            db,
            parent_id=ctx["parent_id"],
            student_id=ctx["student_id"],
        )

    assert exc.value.status_code == 404


async def test_approval_grants_verified_access(db, guardian_context):
    ctx = guardian_context

    relationship = await create_pending_relationship(db, ctx)

    approved = await approve_relationship(
        db,
        staff_id=ctx["staff_id"],
        relationship_id=relationship["_id"],
    )

    assert approved["status"] == "verified"
    assert approved["verified_at"] is not None

    result = await require_verified_relationship(
        db,
        parent_id=ctx["parent_id"],
        student_id=ctx["student_id"],
    )

    assert result["_id"] == relationship["_id"]


async def test_cross_institution_approval_denied(db, guardian_context):
    ctx = guardian_context

    relationship = await create_pending_relationship(db, ctx)

    with pytest.raises(HTTPException) as exc:
        await approve_relationship(
            db,
            staff_id=ctx["other_staff_id"],
            relationship_id=relationship["_id"],
        )

    assert exc.value.status_code == 404


async def test_revocation_blocks_access(db, guardian_context):
    ctx = guardian_context

    relationship = await create_pending_relationship(db, ctx)

    await approve_relationship(
        db,
        staff_id=ctx["staff_id"],
        relationship_id=relationship["_id"],
    )

    revoked = await revoke_relationship(
        db,
        staff_id=ctx["staff_id"],
        relationship_id=relationship["_id"],
        reason="Guardian access withdrawn",
    )

    assert revoked["status"] == "revoked"
    assert revoked["revoked_at"] is not None

    with pytest.raises(HTTPException) as exc:
        await require_verified_relationship(
            db,
            parent_id=ctx["parent_id"],
            student_id=ctx["student_id"],
        )

    assert exc.value.status_code == 404


async def test_duplicate_relationship_rejected(db, guardian_context):
    ctx = guardian_context

    await create_pending_relationship(db, ctx)

    second_invitation = await issue_invitation(db, ctx)

    with pytest.raises(HTTPException) as exc:
        await accept_guardian_invitation(
            db,
            parent_id=ctx["parent_id"],
            token=second_invitation["token"],
        )

    assert exc.value.status_code == 409

    count = await db.parent_relationships.count_documents(
        {
            "parent_id": ctx["parent_id"],
            "student_id": ctx["student_id"],
        }
    )

    assert count == 1

    stored = await db.guardian_invitations.find_one(
        {"token_hash": hash_guardian_token(second_invitation["token"])}
    )

    assert stored["used_at"] is None


async def test_concurrent_acceptance_creates_one_relationship(db, guardian_context):
    ctx = guardian_context

    invitation = await issue_invitation(db, ctx)

    async def accept():
        return await accept_guardian_invitation(
            db,
            parent_id=ctx["parent_id"],
            token=invitation["token"],
        )

    results = await asyncio.gather(
        accept(),
        accept(),
        return_exceptions=True,
    )

    successful = [result for result in results if isinstance(result, dict)]

    failures = [result for result in results if isinstance(result, HTTPException)]

    assert len(successful) == 1
    assert len(failures) == 1
    assert failures[0].status_code == 400

    count = await db.parent_relationships.count_documents(
        {
            "parent_id": ctx["parent_id"],
            "student_id": ctx["student_id"],
        }
    )

    assert count == 1


async def test_parent_can_only_list_own_relationships(db, guardian_context):
    ctx = guardian_context

    await create_pending_relationship(db, ctx)

    own = await list_parent_relationships(
        db,
        parent_id=ctx["parent_id"],
    )

    other = await list_parent_relationships(
        db,
        parent_id=ctx["other_parent_id"],
    )

    assert len(own) == 1
    assert own[0]["parent_id"] == str(ctx["parent_id"])
    assert other == []


async def test_complete_audit_history(db, guardian_context):
    ctx = guardian_context

    relationship = await create_pending_relationship(db, ctx)

    await approve_relationship(
        db,
        staff_id=ctx["staff_id"],
        relationship_id=relationship["_id"],
    )

    await revoke_relationship(
        db,
        staff_id=ctx["staff_id"],
        relationship_id=relationship["_id"],
        reason="Test revocation",
    )

    events = await db.relationship_audit.find(
        {
            "invitation_id": relationship["invitation_id"],
        }
    ).to_list(length=20)

    actions = {event["action"] for event in events}

    assert len(events) == 4

    assert actions == {
        "invitation_issued",
        "invitation_accepted",
        "relationship_approved",
        "relationship_revoked",
    }
