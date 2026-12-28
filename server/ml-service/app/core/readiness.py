"""Thread-safe model readiness state for the ML service.

Tracks initialization and warm-up phases without exposing internal file paths,
secrets, stack traces, or exception messages on public readiness endpoints.
"""

from datetime import datetime, timezone
import threading
import time
from typing import Literal

ReadinessPhase = Literal["starting", "warming_up", "ready", "failed"]


class ModelReadinessState:
    """In-memory readiness tracker for ML model initialization and warm-up."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._phase: ReadinessPhase = "starting"
        self._init_duration_ms: float | None = None
        self._warmup_duration_ms: float | None = None
        self._total_duration_ms: float | None = None
        self._last_error_type: str | None = None
        self._updated_at: float = time.monotonic()

    def reset(self) -> None:
        with self._lock:
            self._phase = "starting"
            self._init_duration_ms = None
            self._warmup_duration_ms = None
            self._total_duration_ms = None
            self._last_error_type = None
            self._updated_at = time.monotonic()

    def mark_warming_up(self) -> None:
        with self._lock:
            self._phase = "warming_up"
            self._last_error_type = None
            self._updated_at = time.monotonic()

    def mark_ready(
        self,
        *,
        load_ms: float = 0.0,
        warmup_ms: float = 0.0,
        total_ms: float = 0.0,
    ) -> None:
        with self._lock:
            self._phase = "ready"
            self._init_duration_ms = round(max(0.0, load_ms), 2)
            self._warmup_duration_ms = round(max(0.0, warmup_ms), 2)
            self._total_duration_ms = round(max(0.0, total_ms), 2)
            self._last_error_type = None
            self._updated_at = time.monotonic()

    def mark_failed(self, *, error_type: str = "InitializationError") -> None:
        safe_type = (
            "".join(ch for ch in str(error_type) if ch.isalnum() or ch in ("_", "."))[
                :64
            ]
            or "InitializationError"
        )
        with self._lock:
            self._phase = "failed"
            self._last_error_type = safe_type
            self._updated_at = time.monotonic()

    def is_ready(self) -> bool:
        with self._lock:
            return self._phase == "ready"

    def public_snapshot(self) -> dict:
        """Minimal, non-sensitive payload safe for unauthenticated readiness probes."""
        with self._lock:
            ready = self._phase == "ready"
            return {
                "status": "ready" if ready else "not_ready",
                "ready": ready,
                "phase": self._phase,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

    def internal_metrics(self) -> dict:
        """Internal diagnostics for structured logs (never returned unauthenticated)."""
        with self._lock:
            return {
                "phase": self._phase,
                "load_ms": self._init_duration_ms,
                "warmup_ms": self._warmup_duration_ms,
                "total_ms": self._total_duration_ms,
                "error_type": self._last_error_type,
            }


readiness_state = ModelReadinessState()
