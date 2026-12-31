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
