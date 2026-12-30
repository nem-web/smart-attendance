import logging
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from app.db.mongo import db
from app.services.attendance_alerts import process_monthly_low_attendance_alerts
from app.services.attendance_device_service import (
    reconcile_pending_device_security_events,
)
from app.services.attendance_socket_service import flush_attendance_data

logger = logging.getLogger(__name__)

DEVICE_SECURITY_RECONCILE_JOB_ID = "reconcile_device_security_events"
DEVICE_SECURITY_RECONCILE_BATCH_SIZE = 100

scheduler = AsyncIOScheduler()


async def reconcile_device_security_events_job(
    database=None,
    limit: int = DEVICE_SECURITY_RECONCILE_BATCH_SIZE,
) -> dict | None:
    """Periodic bounded reconciliation of unsynced device security-audit events."""
    target_db = database if database is not None else db
    try:
        summary = await reconcile_pending_device_security_events(target_db, limit=limit)
    except Exception as exc:
        logger.warning(
            "Device security-event reconciliation batch failed: %s",
            type(exc).__name__,
        )
        return None

    logger.info(
        "Device security-event reconciliation finished: "
        "processed=%s synced=%s failed=%s",
        summary.get("processed", 0),
        summary.get("synced", 0),
        summary.get("failed", 0),
    )
    return summary


def _ensure_job(func, *, job_id: str, **kwargs) -> None:
    if not scheduler.running and scheduler.get_job(job_id) is not None:
        scheduler.remove_job(job_id)
    scheduler.add_job(func, id=job_id, replace_existing=True, **kwargs)


def start_scheduler():
    _ensure_job(
        process_monthly_low_attendance_alerts,
        job_id="monthly_low_attendance_alerts",
        trigger=CronTrigger(day=1, hour=0, minute=0),
        name="Monthly Low Attendance Alerts",
    )

    # Batch flush every 5 minutes
    _ensure_job(
        flush_attendance_data,
        job_id="flush_attendance_data",
        trigger="interval",
        minutes=5,
        name="Flush Attendance Buffer",
        max_instances=1,
    )

    # Bounded reconciliation of failed device security-event writes every 5 minutes
    _ensure_job(
        reconcile_device_security_events_job,
        job_id=DEVICE_SECURITY_RECONCILE_JOB_ID,
        trigger="interval",
        minutes=5,
        name="Reconcile Pending Device Security Events",
        max_instances=1,
        coalesce=True,
    )

    if not scheduler.running:
        scheduler.start()
        logger.info("APScheduler started.")


def shutdown_scheduler():
    if scheduler.running:
        scheduler.shutdown()
        logger.info("APScheduler shut down.")
