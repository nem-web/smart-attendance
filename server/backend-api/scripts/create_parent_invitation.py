"""Deprecated CLI wrapper for creating unified guardian invitations.

Prefer POST /api/parent-relationships/invitations (authorized teacher or admin).
"""

import argparse
import asyncio

from pydantic import EmailStr, TypeAdapter, ValidationError

from app.db.mongo import client, db
from app.services.parent_invitation import create_parent_invitation
from app.services.parent_relationship import issue_guardian_invitation


async def main():
    parser = argparse.ArgumentParser(
        description=(
            "DEPRECATED: Use POST /api/parent-relationships/invitations. "
            "Creates a single-use invitation in the unified guardian_invitations store."
        )
    )
    parser.add_argument("email", help="Intended parent's email address")
    parser.add_argument("--hours", type=int, default=24)
    parser.add_argument(
        "--staff-id",
        help="Authorized teacher or admin user ID (required with --student-id)",
    )
    parser.add_argument(
        "--student-id",
        help="Student document ID (db.students._id) to link upon approval",
    )
    args = parser.parse_args()

    try:
        email = TypeAdapter(EmailStr).validate_python(args.email)
    except ValidationError:
        parser.error("A valid email address is required")

    if args.hours <= 0:
        parser.error("Invitation lifetime must be positive")

    if bool(args.staff_id) != bool(args.student_id):
        parser.error("--staff-id and --student-id must be provided together")

    try:
        print(
            "DEPRECATION NOTICE: Prefer POST /api/parent-relationships/invitations "
            "for teacher/admin-issued guardian invitations."
        )
        if args.staff_id and args.student_id:
            result = await issue_guardian_invitation(
                db,
                staff_id=args.staff_id,
                student_id=args.student_id,
                recipient_email=email,
                expires_in_hours=args.hours,
            )
            token = result["token"]
        else:
            token = await create_parent_invitation(
                db, email, expires_in_hours=args.hours
            )
        print("Parent invitation created.")
        print(f"Expires in {args.hours} hours.")
        print("Share this token securely with the intended recipient:")
        print(token)
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(main())
