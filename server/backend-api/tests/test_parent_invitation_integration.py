from datetime import datetime, timedelta, timezone

import pytest

from app.services.parent_invitation import (
    consume_parent_invitation,
    create_parent_invitation,
    hash_invitation_token,
)


@pytest.mark.asyncio
async def test_valid_invitation(db):
    email = "parent@example.com"
    token = await create_parent_invitation(db, email)

    assert await consume_parent_invitation(db, token, email)

    stored = await db.guardian_invitations.find_one(
        {"token_hash": hash_invitation_token(token)}
    )
    assert stored is not None
    assert stored["used_at"] is not None

    events = await db.relationship_audit.find({"invitation_id": stored["_id"]}).to_list(
        length=10
    )
    assert {e["action"] for e in events} == {
        "invitation_issued",
        "invitation_consumed_registration",
    }


@pytest.mark.asyncio
async def test_reused_invitation(db):
    email = "parent@example.com"
    token = await create_parent_invitation(db, email)

    assert await consume_parent_invitation(db, token, email)
    assert not await consume_parent_invitation(db, token, email)


@pytest.mark.asyncio
async def test_expired_invitation(db):
    email = "parent@example.com"
    token = await create_parent_invitation(db, email)

    await db.guardian_invitations.update_one(
        {"token_hash": hash_invitation_token(token)},
        {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(hours=1)}},
    )

    assert not await consume_parent_invitation(db, token, email)


@pytest.mark.asyncio
async def test_wrong_recipient(db):
    token = await create_parent_invitation(db, "parent@example.com")

    assert not await consume_parent_invitation(db, token, "another@example.com")

    assert await consume_parent_invitation(db, token, "parent@example.com")


@pytest.mark.asyncio
async def test_invalid_invitation(db):
    assert not await consume_parent_invitation(
        db, "invalid-token", "parent@example.com"
    )


@pytest.mark.asyncio
async def test_invitation_consumption_rolls_back(db):
    email = "parent@example.com"
    token = await create_parent_invitation(db, email)

    async with await db.client.start_session() as session:

        async def failed_registration(transaction_session):
            accepted = await consume_parent_invitation(
                db, token, email, session=transaction_session
            )
            assert accepted
            raise RuntimeError("Simulated registration failure")

        with pytest.raises(RuntimeError, match="Simulated registration failure"):
            await session.with_transaction(failed_registration)

    assert await consume_parent_invitation(db, token, email)


@pytest.mark.asyncio
async def test_invitation_matches_email_case_insensitively(db):
    token = await create_parent_invitation(db, "Parent@Example.COM")

    assert not await consume_parent_invitation(db, token, "other@example.com")
    assert await consume_parent_invitation(db, token, "parent@example.com")


@pytest.mark.asyncio
async def test_preexisting_mixed_case_invitation_still_consumes(db):
    from bson import ObjectId

    token = "legacy-mixed-case-token-1234567890"
    now = datetime.now(timezone.utc)
    await db.guardian_invitations.insert_one(
        {
            "_id": ObjectId(),
            "token_hash": hash_invitation_token(token),
            "recipient_email": "Parent.Legacy@Example.COM",
            "student_id": None,
            "institution_id": None,
            "issued_by": None,
            "created_at": now,
            "expires_at": now + timedelta(hours=24),
            "used_at": None,
        }
    )

    assert not await consume_parent_invitation(db, token, "other@example.com")
    assert await consume_parent_invitation(db, token, "parent.legacy@example.com")


@pytest.mark.asyncio
async def test_create_invitation_rolls_back_when_audit_write_fails(db):
    from types import SimpleNamespace

    async def fail_audit(*args, **kwargs):
        raise RuntimeError("Simulated audit failure")

    failing_db = SimpleNamespace(
        client=db.client,
        guardian_invitations=db.guardian_invitations,
        relationship_audit=SimpleNamespace(insert_one=fail_audit),
    )

    with pytest.raises(RuntimeError, match="Simulated audit failure"):
        await create_parent_invitation(failing_db, "parent@example.com")

    assert await db.guardian_invitations.count_documents({}) == 0
