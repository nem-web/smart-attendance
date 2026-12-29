"""Secure, single-use invitations for parent onboarding."""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone


def hash_invitation_token(token: str) -> str:
    """Hash invitation tokens before storing them."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def create_parent_invitation(db, email: str, expires_in_hours: int = 24) -> str:
    """Create an invitation for the intended parent."""
    if expires_in_hours <= 0:
        raise ValueError("Invitation lifetime must be positive")

    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)

    await db.parent_invitations.insert_one(
        {
            "_id": hash_invitation_token(token),
            "email": email.strip(),
            "created_at": now,
            "expires_at": now + timedelta(hours=expires_in_hours),
            "used_at": None,
        }
    )

    return token


async def consume_parent_invitation(
    db, token: str, email: str, *, session=None
) -> bool:
    """Atomically consume a valid invitation for its recipient."""
    now = datetime.now(timezone.utc)

    result = await db.parent_invitations.update_one(
        {
            "_id": hash_invitation_token(token),
            "email": email.strip(),
            "expires_at": {"$gt": now},
            "used_at": None,
        },
        {"$set": {"used_at": now}},
        session=session,
    )

    return result.modified_count == 1
