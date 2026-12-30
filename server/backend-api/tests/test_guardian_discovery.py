"""HTTP integration tests for guardian relationship discovery."""

import pytest
from bson import ObjectId

from app.services.institution_access import (
    GUARDIAN_MANAGE_PERMISSION,
)
from test_parent_relationship_api import (
    auth_header,
    issue_invitation,
)

pytest_plugins = ["test_parent_relationship_api"]

pytestmark = pytest.mark.asyncio

BASE_URL = "/parent-relationships"


async def create_pending(client, ctx):
    token = await issue_invitation(client, ctx)

    response = await client.post(
        f"{BASE_URL}/accept",
        headers=ctx["parent"]["headers"],
        json={"token": token},
    )

    assert response.status_code == 201

    return response.json()


async def test_staff_can_list_pending(client, api_context):
    ctx = api_context

    relationship = await create_pending(client, ctx)

    response = await client.get(
        f"{BASE_URL}/pending",
        headers=ctx["teacher"]["headers"],
    )

    assert response.status_code == 200

    records = response.json()

    assert len(records) == 1
    assert records[0]["id"] == relationship["id"]
    assert records[0]["status"] == "pending"


async def test_parent_cannot_list_pending(client, api_context):
    response = await client.get(
        f"{BASE_URL}/pending",
        headers=api_context["parent"]["headers"],
    )

    assert response.status_code == 403


async def test_unauthenticated_discovery_denied(client):
    response = await client.get(f"{BASE_URL}/pending")

    assert response.status_code == 401


async def test_ordinary_teacher_cannot_list_pending(client, db, api_context):
    ctx = api_context

    await db.institution_memberships.update_one(
        {"user_id": ObjectId(ctx["teacher"]["id"])},
        {"$set": {"permissions": []}},
    )

    response = await client.get(
        f"{BASE_URL}/pending",
        headers=ctx["teacher"]["headers"],
    )

    assert response.status_code == 403


async def test_cross_institution_discovery(client, db, api_context):
    ctx = api_context

    await create_pending(client, ctx)

    teacher_id = ObjectId()
    email = f"{teacher_id}@example.com"

    await db.users.insert_one(
        {
            "_id": teacher_id,
            "name": "Other Institution Teacher",
            "email": email,
            "role": "teacher",
            "is_verified": True,
        }
    )

    await db.institution_memberships.insert_one(
        {
            "user_id": teacher_id,
            "institution_id": ObjectId(),
            "active": True,
            "permissions": [GUARDIAN_MANAGE_PERMISSION],
        }
    )

    response = await client.get(
        f"{BASE_URL}/pending",
        headers=auth_header(
            teacher_id,
            "teacher",
            email,
        ),
    )

    assert response.status_code == 200
    assert response.json() == []


async def test_approved_relationship_not_pending(client, api_context):
    ctx = api_context

    relationship = await create_pending(client, ctx)

    response = await client.post(
        f"{BASE_URL}/{relationship['id']}/approve",
        headers=ctx["teacher"]["headers"],
    )

    assert response.status_code == 200

    response = await client.get(
        f"{BASE_URL}/pending",
        headers=ctx["teacher"]["headers"],
    )

    assert response.status_code == 200
    assert response.json() == []


async def test_pending_pagination(client, api_context):
    ctx = api_context

    relationship = await create_pending(client, ctx)

    response = await client.get(
        f"{BASE_URL}/pending",
        params={"limit": 1, "offset": 0},
        headers=ctx["teacher"]["headers"],
    )

    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["id"] == relationship["id"]

    response = await client.get(
        f"{BASE_URL}/pending",
        params={"limit": 1, "offset": 1},
        headers=ctx["teacher"]["headers"],
    )

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
    ],
)
async def test_invalid_pagination(client, api_context, params):
    response = await client.get(
        f"{BASE_URL}/pending",
        params=params,
        headers=api_context["teacher"]["headers"],
    )

    assert response.status_code == 422


async def test_transferred_student_not_discoverable(client, db, api_context):
    ctx = api_context

    relationship = await create_pending(client, ctx)

    # Confirm the relationship is initially discoverable.
    response = await client.get(
        f"{BASE_URL}/pending",
        headers=ctx["teacher"]["headers"],
    )

    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["id"] == relationship["id"]

    # Retrieve the student's existing account.
    student = await db.students.find_one({"_id": ObjectId(ctx["student_id"])})

    assert student is not None

    # Simulate a transfer to another institution.
    result = await db.institution_memberships.update_one(
        {"user_id": student["userId"]},
        {"$set": {"institution_id": ObjectId()}},
    )

    assert result.modified_count == 1

    # The previous institution must not discover the link.
    response = await client.get(
        f"{BASE_URL}/pending",
        headers=ctx["teacher"]["headers"],
    )

    assert response.status_code == 200
    assert response.json() == []

    # The relationship must remain stored for audit history.
    stored = await db.parent_relationships.find_one(
        {"_id": ObjectId(relationship["id"])}
    )

    assert stored is not None
    assert stored["status"] == "pending"
