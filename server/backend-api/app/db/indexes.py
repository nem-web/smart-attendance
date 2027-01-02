import logging
from weakref import WeakSet

from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING

logger = logging.getLogger("app.db.indexes")

_READY_SECURITY_EVENT_DBS: WeakSet = WeakSet()


def is_security_event_indexes_ready(db: AsyncIOMotorDatabase) -> bool:
    """Return True only if security-event unique indexes were verified on `db`."""
    return db in _READY_SECURITY_EVENT_DBS


def mark_security_event_indexes_unready(db: AsyncIOMotorDatabase) -> None:
    """Mark `db` as not verified ready for security-event persistence."""
    _READY_SECURITY_EVENT_DBS.discard(db)


def reset_security_event_indexes_ready() -> None:
    """Clear cached index readiness state (intended for test isolation)."""
    _READY_SECURITY_EVENT_DBS.clear()


async def verify_security_event_indexes(db: AsyncIOMotorDatabase) -> bool:
    """Verify required unique security-event indexes exist with expected specs."""
    indexes = await db.attendance_security_events.index_information()
    if not isinstance(indexes, dict):
        mark_security_event_indexes_unready(db)
        raise RuntimeError("Invalid index_information() result for security events")

    event_id_idx = indexes.get("idx_sec_event_id_unique")
    if not isinstance(event_id_idx, dict):
        mark_security_event_indexes_unready(db)
        raise RuntimeError("Missing required unique index idx_sec_event_id_unique")
    event_id_key = [tuple(item) for item in event_id_idx.get("key", [])]
    if event_id_key != [("event_id", 1)] or event_id_idx.get("unique") is not True:
        mark_security_event_indexes_unready(db)
        raise RuntimeError("Invalid specification for idx_sec_event_id_unique")

    idem_idx = indexes.get("idx_sec_source_idempotency_unique")
    if not isinstance(idem_idx, dict):
        mark_security_event_indexes_unready(db)
        raise RuntimeError(
            "Missing required unique index idx_sec_source_idempotency_unique"
        )
    idem_key = [tuple(item) for item in idem_idx.get("key", [])]
    if (
        idem_key != [("source", 1), ("idempotency_fingerprint", 1)]
        or idem_idx.get("unique") is not True
        or idem_idx.get("partialFilterExpression")
        != {"idempotency_fingerprint": {"$type": "string"}}
    ):
        mark_security_event_indexes_unready(db)
        raise RuntimeError(
            "Invalid specification for idx_sec_source_idempotency_unique"
        )

    _READY_SECURITY_EVENT_DBS.add(db)
    return True


async def _create_attendance_device_indexes(db: AsyncIOMotorDatabase):
    """Exclusivity indexes for issue #638.  Failure here must be loud:
    without them the one-active/one-owner invariant is not enforced,
    so startup must not silently continue."""
    await db.attendance_device_credentials.create_index(
        [("credential_id_hash", ASCENDING)], unique=True
    )
    await db.attendance_device_credentials.create_index(
        [("user_id", ASCENDING)],
        unique=True,
        partialFilterExpression={"status": "active"},
        name="one_active_attendance_device_per_user",
    )
    await db.attendance_device_credentials.create_index(
        [("user_id", ASCENDING)],
        unique=True,
        partialFilterExpression={"status": "pending"},
        name="one_pending_attendance_device_per_user",
    )
    await db.attendance_device_credentials.create_index(
        [("user_id", ASCENDING), ("status", ASCENDING)]
    )
    await db.attendance_device_audit.create_index(
        [("user_id", ASCENDING), ("created_at", ASCENDING)]
    )
    logger.info("Created indexes for attendance-device collections.")


async def _create_security_event_indexes(db: AsyncIOMotorDatabase):
    """Create security-critical indexes for append-oriented attendance security events.

    Failures propagate loudly so duplicate event_id or idempotency_fingerprint
    races cannot go undetected at startup. No TTL index is created.
    """
    mark_security_event_indexes_unready(db)
    await db.attendance_security_events.create_index(
        [("event_id", ASCENDING)],
        unique=True,
        name="idx_sec_event_id_unique",
    )
    await db.attendance_security_events.create_index(
        [("source", ASCENDING), ("idempotency_fingerprint", ASCENDING)],
        unique=True,
        partialFilterExpression={"idempotency_fingerprint": {"$type": "string"}},
        name="idx_sec_source_idempotency_unique",
    )
    await db.attendance_security_events.create_index(
        [("recorded_at", DESCENDING)],
        name="idx_sec_recorded_at",
    )
    await db.attendance_security_events.create_index(
        [("event_type", ASCENDING), ("occurred_at", DESCENDING)],
        name="idx_sec_type_occurred",
    )
    await db.attendance_security_events.create_index(
        [("student_id", ASCENDING), ("occurred_at", DESCENDING)],
        name="idx_sec_student_occurred",
    )
    await db.attendance_security_events.create_index(
        [("actor_id", ASCENDING), ("occurred_at", DESCENDING)],
        name="idx_sec_actor_occurred",
    )
    await db.attendance_security_events.create_index(
        [("attendance_session_id", ASCENDING), ("occurred_at", DESCENDING)],
        name="idx_sec_att_session_occurred",
    )
    await db.attendance_security_events.create_index(
        [("correlation_id", ASCENDING)],
        name="idx_sec_correlation_id",
    )
    await verify_security_event_indexes(db)


async def create_indexes(db: AsyncIOMotorDatabase):
    """
    Creates necessary indexes for MongoDB collections to improve query performance.
    Arguments:
        db: The MongoDB database instance (AsyncIOMotorDatabase).
    """
    # Security-critical exclusivity and audit indexes first; propagate failures.
    await _create_attendance_device_indexes(db)
    await _create_security_event_indexes(db)
    try:
        # Users Collection
        await db.users.create_index([("email", ASCENDING)], unique=True)
        await db.users.create_index(
            [("email_normalized", ASCENDING)],
            unique=True,
            partialFilterExpression={"email_normalized": {"$type": "string"}},
            name="unique_user_email_normalized",
        )
        await db.users.create_index([("role", ASCENDING)])
        logger.info("Created indexes for users collection.")

        # Students Collection
        await db.students.create_index([("user_id", ASCENDING)])
        await db.students.create_index([("subject_ids", ASCENDING)])
        logger.info("Created indexes for students collection.")

        # Subjects Collection
        await db.subjects.create_index([("teacher_id", ASCENDING)])
        await db.subjects.create_index([("student_ids", ASCENDING)])
        logger.info("Created indexes for subjects collection.")

        # Attendance Records Collection
        await db.attendance_records.create_index(
            [("subject_id", ASCENDING), ("date", ASCENDING)]
        )
        await db.attendance_records.create_index([("student_id", ASCENDING)])
        logger.info("Created indexes for attendance_records collection.")

        # Refresh Tokens Collection (H-06): TTL removes expired tokens.
        await db.refresh_tokens.create_index(
            [("expires_at", ASCENDING)], expireAfterSeconds=0
        )
        logger.info("Created indexes for refresh_tokens collection.")

        # Push Subscriptions Collection
        # 1. Unique index on endpoint: one record per browser.
        await db.push_subscriptions.create_index([("endpoint", ASCENDING)], unique=True)
        # 2. Index on user_id: Optimizes finding the browsers to push to.
        await db.push_subscriptions.create_index([("user_id", ASCENDING)])
        logger.info("Created indexes for push_subscriptions collection.")

        # Holidays Collection: prevent duplicate dates per teacher on concurrent writes.
        await db.holidays.create_index(
            [("teacher_id", ASCENDING), ("date", ASCENDING)], unique=True
        )
        logger.info("Created indexes for holidays collection.")

        logger.info("All database indexes created successfully.")
    except Exception as e:
        logger.error(f"Error creating database indexes: {e}")


async def ensure_parent_relationship_indexes(
    db: AsyncIOMotorDatabase,
):
    """Enforce security invariants for guardian relationships."""

    await db.users.create_index(
        [("email_normalized", ASCENDING)],
        unique=True,
        partialFilterExpression={"email_normalized": {"$type": "string"}},
        name="unique_user_email_normalized",
    )

    await db.institution_memberships.create_index(
        [("user_id", ASCENDING)],
        unique=True,
        name="unique_institution_membership",
    )

    await db.institution_memberships.create_index(
        [("institution_id", ASCENDING), ("active", ASCENDING)],
        name="institution_active_members",
    )

    await db.guardian_invitations.create_index(
        [("token_hash", ASCENDING)],
        unique=True,
        name="unique_guardian_invitation_token",
    )

    await db.guardian_invitations.create_index(
        [
            ("student_id", ASCENDING),
            ("recipient_email", ASCENDING),
        ],
        name="guardian_invitation_recipient",
    )

    await db.guardian_invitations.create_index(
        [("expires_at", ASCENDING)],
        expireAfterSeconds=0,
        partialFilterExpression={"used_at": {"$type": "null"}},
        name="guardian_invitation_unused_ttl",
    )

    await db.parent_relationships.create_index(
        [
            ("parent_id", ASCENDING),
            ("student_id", ASCENDING),
        ],
        unique=True,
        name="unique_parent_student_relationship",
    )

    await db.parent_relationships.create_index(
        [("parent_id", ASCENDING), ("status", ASCENDING)],
        name="parent_relationship_status",
    )

    await db.parent_relationships.create_index(
        [
            ("institution_id", ASCENDING),
            ("student_id", ASCENDING),
            ("status", ASCENDING),
        ],
        name="institution_student_relationships",
    )

    await db.relationship_audit.create_index(
        [
            ("relationship_id", ASCENDING),
            ("created_at", ASCENDING),
        ],
        name="relationship_audit_history",
    )

    await db.relationship_audit.create_index(
        [
            ("invitation_id", ASCENDING),
            ("created_at", ASCENDING),
        ],
        name="relationship_audit_invitation",
    )

    logger.info("Created indexes for parent relationships.")
