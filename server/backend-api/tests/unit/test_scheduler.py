import logging
from unittest.mock import AsyncMock, patch

import pytest

from app.core.scheduler import (
    DEVICE_SECURITY_RECONCILE_BATCH_SIZE,
    DEVICE_SECURITY_RECONCILE_JOB_ID,
    reconcile_device_security_events_job,
    scheduler,
    shutdown_scheduler,
    start_scheduler,
)


def test_scheduler_starts_and_shuts_down():
    """Verify the scheduler can start and shut down without errors."""
    with patch.object(scheduler, "start") as mock_start:
        start_scheduler()
        mock_start.assert_called_once()
    with patch.object(scheduler, "shutdown") as mock_shutdown:
        with patch.object(
            type(scheduler), "running", new_callable=lambda: property(lambda s: True)
        ):
            shutdown_scheduler()
        mock_shutdown.assert_called_once()


def test_scheduler_double_shutdown():
    """Shutting down a non-running scheduler should be a no-op."""
    with patch.object(scheduler, "shutdown") as mock_shutdown:
        shutdown_scheduler()
        mock_shutdown.assert_not_called()


def test_device_reconciliation_job_registered_without_duplicates():
    """Repeated start_scheduler() calls must not duplicate the reconciliation job."""
    with patch.object(scheduler, "start"):
        start_scheduler()
        start_scheduler()
        jobs = [
            j for j in scheduler.get_jobs() if j.id == DEVICE_SECURITY_RECONCILE_JOB_ID
        ]
        assert len(jobs) == 1
        assert jobs[0].max_instances == 1
        assert jobs[0].coalesce is True


@pytest.mark.asyncio
async def test_reconcile_job_passes_bounded_batch_and_logs_safely(caplog):
    mock_db = object()
    mock_reconcile = AsyncMock(return_value={"processed": 2, "synced": 2, "failed": 0})
    with (
        patch(
            "app.core.scheduler.reconcile_pending_device_security_events",
            new=mock_reconcile,
        ),
        caplog.at_level(logging.INFO),
    ):
        result = await reconcile_device_security_events_job(database=mock_db)

    assert result == {"processed": 2, "synced": 2, "failed": 0}
    mock_reconcile.assert_awaited_once_with(
        mock_db, limit=DEVICE_SECURITY_RECONCILE_BATCH_SIZE
    )
    assert "processed=2 synced=2 failed=0" in caplog.text


@pytest.mark.asyncio
async def test_reconcile_job_handles_failure_and_allows_subsequent_retry(caplog):
    mock_db = object()
    mock_reconcile = AsyncMock(
        side_effect=[
            RuntimeError("db unavailable"),
            {"processed": 1, "synced": 1, "failed": 0},
        ]
    )
    with (
        patch(
            "app.core.scheduler.reconcile_pending_device_security_events",
            new=mock_reconcile,
        ),
        caplog.at_level(logging.WARNING),
    ):
        first = await reconcile_device_security_events_job(database=mock_db, limit=25)
        second = await reconcile_device_security_events_job(database=mock_db, limit=25)

    assert first is None
    assert "RuntimeError" in caplog.text
    assert second == {"processed": 1, "synced": 1, "failed": 0}
    assert mock_reconcile.await_count == 2
