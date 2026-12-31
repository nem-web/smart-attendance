"""Policy for using QR check-ins when face attendance fails for technical reasons.

A live room has a mode. A "qr" room is ordinary QR attendance and always issues
codes. A "face" room issues none until its teacher has enabled the fallback and
opened it for a technical failure. A face that does not match, or that fails the
liveness check, is an answer from a working service. It never opens the fallback.
"""

import time
from typing import Any

MODE_QR = "qr"
MODE_FACE = "face"
MODES = frozenset({MODE_QR, MODE_FACE})

ML_TIMEOUT = "ml_timeout"
ML_UNAVAILABLE = "ml_unavailable"
ML_ERROR = "ml_error"

# The camera and network belong to the teacher's device, so only that device can
# report these. The server must see an ML failure itself before it accepts one.
TEACHER_REPORTED_REASONS = frozenset({"camera_unavailable", "network_interruption"})

# A frame this recent shows that the teacher's camera and network work. The page
# sends about one frame a second.
RECENT_FRAME_SECONDS = 5


def new_policy() -> dict[str, Any]:
    return {
        "enabled": False,
        # Latest technical failure seen by the server. A processed frame clears it.
        "failure": None,
        "last_frame_at": None,
        # Why the fallback is open, or None while it is closed.
        "reason": None,
        "source": None,
        # Counts of face results, kept for review. They are not student counts.
        "liveness_failures": 0,
        "unmatched_faces": 0,
    }


def set_enabled(policy: dict[str, Any], enabled: bool) -> None:
    policy["enabled"] = enabled
    if not enabled:
        policy["reason"] = policy["source"] = None


def is_unused(policy: dict[str, Any]) -> bool:
    return not (
        policy["enabled"] or policy["liveness_failures"] or policy["unmatched_faces"]
    )


def record_frame(policy: dict[str, Any], unmatched: list[dict[str, Any]]) -> None:
    """A processed frame proves that the camera, network and ML service work."""
    policy["failure"] = None
    policy["last_frame_at"] = time.monotonic()
    spoofed = sum(result["status"] == "spoof" for result in unmatched)
    policy["liveness_failures"] += spoofed
    policy["unmatched_faces"] += len(unmatched) - spoofed


def is_teacher_reported(reason: Any) -> bool:
    return isinstance(reason, str) and reason in TEACHER_REPORTED_REASONS


def frame_is_recent(policy: dict[str, Any]) -> bool:
    last = policy["last_frame_at"]
    return last is not None and time.monotonic() - last < RECENT_FRAME_SECONDS


def open_fallback(
    policy: dict[str, Any], reported: Any = None, probed: str | None = None
) -> bool:
    """Open the fallback if there is a technical failure. Return True if open."""
    policy["reason"] = policy["source"] = None
    if not policy["enabled"]:
        return False
    observed = policy["failure"] or probed
    if observed:
        policy["reason"], policy["source"] = observed, "server"
    elif is_teacher_reported(reported) and not frame_is_recent(policy):
        policy["reason"], policy["source"] = reported, "teacher"
    return policy["reason"] is not None


def allows_qr(room: dict[str, Any]) -> bool:
    if room.get("mode", MODE_QR) == MODE_QR:
        return True
    policy = room.get("fallback") or {}
    return bool(policy.get("enabled") and policy.get("reason"))


def receipt(room: dict[str, Any]) -> dict[str, Any] | None:
    """Describe the open fallback for a check-in, or None for ordinary QR."""
    if room.get("mode", MODE_QR) == MODE_QR:
        return None
    policy = room["fallback"]
    return {
        "reason": policy["reason"],
        "source": policy["source"],
        "session_liveness_failures": policy["liveness_failures"],
        "session_unmatched_faces": policy["unmatched_faces"],
    }
