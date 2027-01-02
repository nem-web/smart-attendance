"""Provision trusted institution memberships for existing accounts."""

import argparse
import asyncio
from datetime import datetime, timezone

from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from app.db.indexes import ensure_parent_relationship_indexes
from app.db.mongo import client, db
from app.services.institution_access import (
    GUARDIAN_MANAGE_PERMISSION,
    GUARDIAN_STAFF_ROLES,
)


async def provision_member(
    db,
    user_id,
    institution_id,
    grant_guardian_access=False,
):
    """Assign an existing account to a trusted institution."""

    if not ObjectId.is_valid(user_id):
        raise ValueError("Invalid user ID")

    if not ObjectId.is_valid(institution_id):
        raise ValueError("Invalid institution ID")

    user_id = ObjectId(user_id)
    institution_id = ObjectId(institution_id)

    user = await db.users.find_one({"_id": user_id})

    if not user:
        raise ValueError("User does not exist")

    if user.get("role") not in ("student", *GUARDIAN_STAFF_ROLES):
        raise ValueError("Only students, teachers, and admins can be provisioned")

    if user.get("is_verified") is not True:
        raise ValueError("User account must be verified")

    if grant_guardian_access and user["role"] not in GUARDIAN_STAFF_ROLES:
        raise ValueError(
            "Guardian management is restricted to authorized teachers and admins"
        )

    permissions = []

    if grant_guardian_access:
        permissions.append(GUARDIAN_MANAGE_PERMISSION)

    await ensure_parent_relationship_indexes(db)

    try:
        await db.institution_memberships.insert_one(
            {
                "user_id": user_id,
                "institution_id": institution_id,
                "permissions": permissions,
                "active": True,
                "created_at": datetime.now(timezone.utc),
                "provisioned_by": "server_operator",
            }
        )
    except DuplicateKeyError as exc:
        raise ValueError("Membership already exists; refusing to overwrite it") from exc


async def main():
    parser = argparse.ArgumentParser(
        description="Provision a trusted institution member."
    )

    parser.add_argument("user_id")
    parser.add_argument("institution_id")

    parser.add_argument(
        "--guardian-manager",
        action="store_true",
        help="Grant guardian-management permission to a teacher or admin",
    )

    args = parser.parse_args()

    try:
        await provision_member(
            db,
            args.user_id,
            args.institution_id,
            args.guardian_manager,
        )
        print("Institution membership created successfully.")
    except ValueError as exc:
        parser.error(str(exc))
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(main())
