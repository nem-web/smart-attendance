from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.institution_access import email_match_query
from app.services.parent_invitation import (
    consume_parent_invitation,
    consume_registration_invitation,
    create_parent_invitation,
    hash_invitation_token,
)


def make_db(invitations, audit):
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.__aexit__.return_value = False

    async def with_transaction(fn):
        return await fn(session)

    session.with_transaction.side_effect = with_transaction
    client = SimpleNamespace(start_session=AsyncMock(return_value=session))
    return SimpleNamespace(
        client=client,
        guardian_invitations=invitations,
        relationship_audit=audit,
    ), session


@pytest.mark.asyncio
async def test_create_invitation_stores_hash_normalized_email_and_audit():
    invitations = AsyncMock()
    audit = AsyncMock()
    db, session = make_db(invitations, audit)

    token = await create_parent_invitation(db, " Parent@Example.COM ")

    document = invitations.insert_one.call_args.args[0]

    assert document["token_hash"] == hash_invitation_token(token)
    assert document["token_hash"] != token
    assert "token" not in document
    assert document["recipient_email"] == "parent@example.com"
    assert document["used_at"] is None
    assert document["expires_at"] > datetime.now(timezone.utc)
    assert invitations.insert_one.call_args.kwargs["session"] is session

    audit_doc = audit.insert_one.call_args.args[0]
    assert audit_doc["action"] == "invitation_issued"
    assert audit_doc["invitation_id"] == document["_id"]
    assert token not in str(audit_doc)
    assert audit.insert_one.call_args.kwargs["session"] is session


@pytest.mark.asyncio
async def test_invitation_tokens_are_unique():
    db, _ = make_db(AsyncMock(), AsyncMock())

    first = await create_parent_invitation(db, "parent@example.com")
    second = await create_parent_invitation(db, "parent@example.com")

    assert first != second


@pytest.mark.asyncio
@pytest.mark.parametrize("hours", [0, -1])
async def test_invalid_invitation_lifetime(hours):
    invitations = AsyncMock()
    audit = AsyncMock()
    db, _ = make_db(invitations, audit)

    with pytest.raises(ValueError):
        await create_parent_invitation(db, "parent@example.com", hours)

    invitations.insert_one.assert_not_called()
    audit.insert_one.assert_not_called()


@pytest.mark.asyncio
async def test_consume_invitation_uses_atomic_filters_and_case_insensitive_email():
    now = datetime.now(timezone.utc)
    invitations = AsyncMock()
    invitations.find_one_and_update.return_value = {
        "_id": "inv-1",
        "student_id": None,
        "institution_id": None,
        "used_at": now,
    }
    audit = AsyncMock()
    db = SimpleNamespace(guardian_invitations=invitations, relationship_audit=audit)
    session = object()

    accepted = await consume_parent_invitation(
        db, "sample-token", "  PARENT@Example.com  ", session=session
    )

    assert accepted is True

    query, update = invitations.find_one_and_update.call_args.args

    assert query["token_hash"] == hash_invitation_token("sample-token")
    assert query["recipient_email"] == email_match_query("parent@example.com")
    assert query["used_at"] is None
    assert "$gt" in query["expires_at"]
    assert "$set" in update
    assert "used_at" in update["$set"]
    assert invitations.find_one_and_update.call_args.kwargs["session"] is session

    audit_doc = audit.insert_one.call_args.args[0]
    assert audit_doc["action"] == "invitation_consumed_registration"
    assert audit_doc["invitation_id"] == "inv-1"
    assert audit.insert_one.call_args.kwargs["session"] is session


@pytest.mark.asyncio
async def test_unmatched_invitation_is_rejected_without_audit():
    invitations = AsyncMock()
    invitations.find_one_and_update.return_value = None
    audit = AsyncMock()
    db = SimpleNamespace(guardian_invitations=invitations, relationship_audit=audit)

    assert not await consume_parent_invitation(
        db, "invalid-token", "parent@example.com"
    )
    assert (
        await consume_registration_invitation(db, "invalid-token", "parent@example.com")
        is None
    )
    audit.insert_one.assert_not_called()
