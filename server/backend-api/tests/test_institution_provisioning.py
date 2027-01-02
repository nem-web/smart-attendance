"""Integration tests for trusted institution provisioning."""

import pytest
from bson import ObjectId

from app.services.institution_access import (
    GUARDIAN_MANAGE_PERMISSION,
)
from scripts.provision_institution_member import provision_member

pytestmark = pytest.mark.asyncio


async def create_account(db, role, verified=True):
    user_id = ObjectId()

    await db.users.insert_one(
        {
            "_id": user_id,
            "name": "Test Account",
            "email": f"{user_id}@example.com",
            "role": role,
            "is_verified": verified,
        }
    )

    return user_id


async def test_provision_student(db):
    user_id = await create_account(db, "student")
    institution_id = ObjectId()

    await provision_member(db, user_id, institution_id)

    membership = await db.institution_memberships.find_one({"user_id": user_id})

    assert membership is not None
    assert membership["institution_id"] == institution_id
    assert membership["active"] is True
    assert membership["permissions"] == []


async def test_provision_guardian_manager(db):
    user_id = await create_account(db, "teacher")

    await provision_member(db, user_id, ObjectId(), True)

    membership = await db.institution_memberships.find_one({"user_id": user_id})

    assert membership is not None
    assert GUARDIAN_MANAGE_PERMISSION in membership["permissions"]


async def test_provision_admin_guardian_manager(db):
    user_id = await create_account(db, "admin")

    await provision_member(db, user_id, ObjectId(), True)

    membership = await db.institution_memberships.find_one({"user_id": user_id})

    assert membership is not None
    assert GUARDIAN_MANAGE_PERMISSION in membership["permissions"]


async def test_student_cannot_manage_guardians(db):
    user_id = await create_account(db, "student")

    with pytest.raises(ValueError):
        await provision_member(db, user_id, ObjectId(), True)

    assert await db.institution_memberships.count_documents({"user_id": user_id}) == 0


async def test_unverified_account_rejected(db):
    user_id = await create_account(db, "teacher", verified=False)

    with pytest.raises(ValueError):
        await provision_member(db, user_id, ObjectId(), True)


async def test_parent_provisioning_rejected(db):
    user_id = await create_account(db, "parent")

    with pytest.raises(ValueError):
        await provision_member(db, user_id, ObjectId())


async def test_nonexistent_account_rejected(db):
    with pytest.raises(ValueError):
        await provision_member(db, ObjectId(), ObjectId())


async def test_duplicate_membership_rejected(db):
    user_id = await create_account(db, "teacher")
    institution_id = ObjectId()

    await provision_member(db, user_id, institution_id)

    with pytest.raises(ValueError):
        await provision_member(db, user_id, ObjectId(), True)

    membership = await db.institution_memberships.find_one({"user_id": user_id})

    assert membership["institution_id"] == institution_id
    assert membership["permissions"] == []

    assert await db.institution_memberships.count_documents({"user_id": user_id}) == 1


@pytest.mark.parametrize(
    "user_id,institution_id",
    [
        ("invalid", ObjectId()),
        (ObjectId(), "invalid"),
    ],
)
async def test_invalid_identifiers_rejected(db, user_id, institution_id):
    with pytest.raises(ValueError):
        await provision_member(db, user_id, institution_id)
