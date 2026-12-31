"""HTTP integration tests for guardian relationship endpoints."""

from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from bson import ObjectId
from jose import jwt

from app.core.config import settings
from app.db.indexes import ensure_parent_relationship_indexes
from app.services.institution_access import GUARDIAN_MANAGE_PERMISSION

pytestmark = pytest.mark.asyncio

BASE_URL = "/parent-relationships"


def auth_header(user_id, role, email):
    token = jwt.encode(
        {
            "sub": str(user_id),
            "role": role,
            "email": email,
            "exp": datetime.now(timezone.utc) + timedelta(hours=1),
        },
        settings.JWT_SECRET,
        algorithm="HS256",
    )

    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def api_context(db):
    await ensure_parent_relationship_indexes(db)

    institution_id = ObjectId()

    async def create_account(role, verified=True):
        user_id = ObjectId()
        email = f"{user_id}@example.com"

        await db.users.insert_one(
            {
                "_id": user_id,
                "email": email,
                "name": f"Test {role}",
                "role": role,
                "is_verified": verified,
            }
        )

        return {
            "id": user_id,
            "email": email,
            "headers": auth_header(user_id, role, email),
        }

    teacher = await create_account("teacher")
    admin = await create_account("admin")
    parent = await create_account("parent")
    other_parent = await create_account("parent")
    unverified_parent = await create_account("parent", verified=False)
    student = await create_account("student")

    await db.institution_memberships.insert_many(
        [
            {
                "user_id": teacher["id"],
                "institution_id": institution_id,
                "active": True,
                "permissions": [GUARDIAN_MANAGE_PERMISSION],
            },
            {
                "user_id": admin["id"],
                "institution_id": institution_id,
                "active": True,
                "permissions": [GUARDIAN_MANAGE_PERMISSION],
            },
            {
                "user_id": student["id"],
                "institution_id": institution_id,
                "active": True,
                "permissions": [],
            },
        ]
    )

    student_id = ObjectId()

    await db.students.insert_one(
        {
            "_id": student_id,
            "userId": student["id"],
            "name": "Test Student",
        }
    )

    return {
        "teacher": teacher,
        "admin": admin,
        "parent": parent,
        "other_parent": other_parent,
        "unverified_parent": unverified_parent,
        "student_id": str(student_id),
    }


async def issue_invitation(client, ctx):
    response = await client.post(
        f"{BASE_URL}/invitations",
        headers=ctx["teacher"]["headers"],
        json={
            "student_id": ctx["student_id"],
            "recipient_email": ctx["parent"]["email"],
        },
    )

    assert response.status_code == 201, response.text

    return response.json()["token"]


async def test_unauthenticated_request_denied(client):
    response = await client.get(f"{BASE_URL}/me")

    assert response.status_code == 401


async def test_complete_http_lifecycle(client, api_context):
    ctx = api_context

    token = await issue_invitation(client, ctx)

    accepted = await client.post(
        f"{BASE_URL}/accept",
        headers=ctx["parent"]["headers"],
        json={"token": token},
    )

    assert accepted.status_code == 201, accepted.text

    relationship = accepted.json()

    assert relationship["status"] == "pending"

    relationship_id = relationship["id"]

    approved = await client.post(
        f"{BASE_URL}/{relationship_id}/approve",
        headers=ctx["teacher"]["headers"],
    )

    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "verified"

    revoked = await client.post(
        f"{BASE_URL}/{relationship_id}/revoke",
        headers=ctx["teacher"]["headers"],
        json={"reason": "Guardian access withdrawn"},
    )

    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["status"] == "revoked"

    listed = await client.get(
        f"{BASE_URL}/me",
        headers=ctx["parent"]["headers"],
    )

    assert listed.status_code == 200
    assert len(listed.json()) == 1
    assert listed.json()[0]["status"] == "revoked"


async def test_parent_cannot_issue_invitation(client, api_context):
    ctx = api_context

    response = await client.post(
        f"{BASE_URL}/invitations",
        headers=ctx["parent"]["headers"],
        json={
            "student_id": ctx["student_id"],
            "recipient_email": ctx["parent"]["email"],
        },
    )

    assert response.status_code == 403


async def test_wrong_parent_cannot_accept_http(client, api_context):
    ctx = api_context

    token = await issue_invitation(client, ctx)

    response = await client.post(
        f"{BASE_URL}/accept",
        headers=ctx["other_parent"]["headers"],
        json={"token": token},
    )

    assert response.status_code == 400


async def test_unverified_parent_denied(client, api_context):
    response = await client.get(
        f"{BASE_URL}/me",
        headers=api_context["unverified_parent"]["headers"],
    )

    assert response.status_code == 403


async def test_invalid_student_id_rejected(client, api_context):
    ctx = api_context

    response = await client.post(
        f"{BASE_URL}/invitations",
        headers=ctx["teacher"]["headers"],
        json={
            "student_id": "invalid-id",
            "recipient_email": ctx["parent"]["email"],
        },
    )

    assert response.status_code == 422


async def test_invalid_expiry_rejected(client, api_context):
    ctx = api_context

    response = await client.post(
        f"{BASE_URL}/invitations",
        headers=ctx["teacher"]["headers"],
        json={
            "student_id": ctx["student_id"],
            "recipient_email": ctx["parent"]["email"],
            "expires_in_hours": 999,
        },
    )

    assert response.status_code == 422


async def test_parent_cannot_approve_relationship(client, api_context):
    ctx = api_context

    token = await issue_invitation(client, ctx)

    accepted = await client.post(
        f"{BASE_URL}/accept",
        headers=ctx["parent"]["headers"],
        json={"token": token},
    )

    assert accepted.status_code == 201

    relationship_id = accepted.json()["id"]

    response = await client.post(
        f"{BASE_URL}/{relationship_id}/approve",
        headers=ctx["parent"]["headers"],
    )

    assert response.status_code == 403


async def test_parent_cannot_list_another_parents_links(client, api_context):
    ctx = api_context

    token = await issue_invitation(client, ctx)

    accepted = await client.post(
        f"{BASE_URL}/accept",
        headers=ctx["parent"]["headers"],
        json={"token": token},
    )

    assert accepted.status_code == 201

    response = await client.get(
        f"{BASE_URL}/me",
        headers=ctx["other_parent"]["headers"],
    )

    assert response.status_code == 200
    assert response.json() == []


async def test_admin_can_issue_approve_and_revoke_invitation(client, api_context):
    ctx = api_context

    issued = await client.post(
        f"{BASE_URL}/invitations",
        headers=ctx["admin"]["headers"],
        json={
            "student_id": ctx["student_id"],
            "recipient_email": ctx["parent"]["email"].upper(),
        },
    )
    assert issued.status_code == 201, issued.text

    accepted = await client.post(
        f"{BASE_URL}/accept",
        headers=ctx["parent"]["headers"],
        json={"token": issued.json()["token"]},
    )
    assert accepted.status_code == 201, accepted.text
    relationship_id = accepted.json()["id"]

    approved = await client.post(
        f"{BASE_URL}/{relationship_id}/approve",
        headers=ctx["admin"]["headers"],
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "verified"

    revoked = await client.post(
        f"{BASE_URL}/{relationship_id}/revoke",
        headers=ctx["admin"]["headers"],
        json={"reason": "Admin revoked access"},
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["status"] == "revoked"


async def test_accept_and_issue_endpoints_are_rate_limited(client, api_context):
    from app.core.limiter import limiter

    ctx = api_context
    original_enabled = limiter.enabled
    limiter.enabled = True
    try:
        # RATE_LIMIT_PARENT_INVITE_ACCEPT defaults to 5/minute
        for _ in range(5):
            res = await client.post(
                f"{BASE_URL}/accept",
                headers=ctx["parent"]["headers"],
                json={"token": "x" * 32},
            )
            assert res.status_code == 400

        blocked_accept = await client.post(
            f"{BASE_URL}/accept",
            headers=ctx["parent"]["headers"],
            json={"token": "x" * 32},
        )
        assert blocked_accept.status_code == 429

        # RATE_LIMIT_PARENT_INVITE_CREATE defaults to 10/minute
        for _ in range(10):
            res = await client.post(
                f"{BASE_URL}/invitations",
                headers=ctx["teacher"]["headers"],
                json={
                    "student_id": ctx["student_id"],
                    "recipient_email": ctx["parent"]["email"],
                },
            )
            assert res.status_code == 201

        blocked_issue = await client.post(
            f"{BASE_URL}/invitations",
            headers=ctx["teacher"]["headers"],
            json={
                "student_id": ctx["student_id"],
                "recipient_email": ctx["parent"]["email"],
            },
        )
        assert blocked_issue.status_code == 429
    finally:
        limiter.enabled = original_enabled


async def test_parent_relationship_indexes_include_unused_ttl_and_audit(db):
    await ensure_parent_relationship_indexes(db)

    invitation_indexes = await db.guardian_invitations.index_information()
    assert "guardian_invitation_unused_ttl" in invitation_indexes
    ttl_idx = invitation_indexes["guardian_invitation_unused_ttl"]
    assert ttl_idx["expireAfterSeconds"] == 0
    assert ttl_idx["partialFilterExpression"] == {"used_at": {"$type": "null"}}

    audit_indexes = await db.relationship_audit.index_information()
    assert "relationship_audit_invitation" in audit_indexes
