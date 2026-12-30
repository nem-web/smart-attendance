"""Generate parent invitations for authorized server operators."""

import argparse
import asyncio

from pydantic import EmailStr, TypeAdapter, ValidationError

from app.db.mongo import client, db
from app.services.parent_invitation import create_parent_invitation


async def main():
    parser = argparse.ArgumentParser(
        description="Create a single-use parent registration invitation."
    )
    parser.add_argument("email", help="Intended parent's email address")
    parser.add_argument("--hours", type=int, default=24)
    args = parser.parse_args()

    try:
        email = TypeAdapter(EmailStr).validate_python(args.email)
    except ValidationError:
        parser.error("A valid email address is required")

    if args.hours <= 0:
        parser.error("Invitation lifetime must be positive")

    try:
        token = await create_parent_invitation(db, email, expires_in_hours=args.hours)
        print("Parent invitation created.")
        print(f"Expires in {args.hours} hours.")
        print("Share this token securely with the intended recipient:")
        print(token)
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(main())
