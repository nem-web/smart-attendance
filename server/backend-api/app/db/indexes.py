import logging
from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ASCENDING

logger = logging.getLogger("app.db.indexes")


async def create_indexes(db: AsyncIOMotorDatabase):
    """
    Creates necessary indexes for MongoDB collections to improve query performance.
    Arguments:
        db: The MongoDB database instance (AsyncIOMotorDatabase).
    """
    try:
        # Users Collection
        await db.users.create_index([("email", ASCENDING)], unique=True)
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

        # Attendance-device registry (issue #638). These unique/partial
        # indexes are the concurrency guard for exclusivity: one owner
        # per credential, one active and one pending claim per student.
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

        logger.info("All database indexes created successfully.")
    except Exception as e:
        logger.error(f"Error creating database indexes: {e}")
