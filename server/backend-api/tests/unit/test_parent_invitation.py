from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.parent_invitation import (
    consume_parent_invitation,
    create_parent_invitation,
    hash_invitation_token,
)


@pytest.mark.asyncio
async def test_create_invitation_stores_hash_not_raw_token():
    collection = AsyncMock()
    db = SimpleNamespace(parent_invitations=collection)

    token = await create_parent_invitation(db, "Parent@example.com")

    document = collection.insert_one.call_args.args[0]

    assert document["_id"] == hash_invitation_token(token)
    assert document["_id"] != token
    assert document["email"] == "Parent@example.com"
    assert document["used_at"] is None
    assert document["expires_at"] > datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_invitation_tokens_are_unique():
    db = SimpleNamespace(parent_invitations=AsyncMock())

    first = await create_parent_invitation(db, "parent@example.com")
    second = await create_parent_invitation(db, "parent@example.com")

    assert first != second


@pytest.mark.asyncio
@pytest.mark.parametrize("hours", [0, -1])
async def test_invalid_invitation_lifetime(hours):
    collection = AsyncMock()
    db = SimpleNamespace(parent_invitations=collection)

    with pytest.raises(ValueError):
        await create_parent_invitation(db, "parent@example.com", hours)

    collection.insert_one.assert_not_called()


@pytest.mark.asyncio
async def test_consume_invitation_uses_atomic_filters():
    collection = AsyncMock()
    collection.update_one.return_value = SimpleNamespace(modified_count=1)
    db = SimpleNamespace(parent_invitations=collection)
    session = object()

    accepted = await consume_parent_invitation(
        db, "sample-token", "Parent@example.com", session=session
    )

    assert accepted is True

    query, update = collection.update_one.call_args.args

    assert query["_id"] == hash_invitation_token("sample-token")
    assert query["email"] == "Parent@example.com"
    assert query["used_at"] is None
    assert "$gt" in query["expires_at"]
    assert "$set" in update
    assert "used_at" in update["$set"]
    assert collection.update_one.call_args.kwargs["session"] is session


@pytest.mark.asyncio
async def test_unmatched_invitation_is_rejected():
    collection = AsyncMock()
    collection.update_one.return_value = SimpleNamespace(modified_count=0)
    db = SimpleNamespace(parent_invitations=collection)

    assert not await consume_parent_invitation(
        db, "invalid-token", "parent@example.com"
    )
