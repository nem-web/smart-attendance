from fastapi import APIRouter
from fastapi.responses import JSONResponse
from datetime import datetime, timezone
import psutil
import shutil

from app.core.readiness import readiness_state

router = APIRouter()


def get_uptime():
    try:
        p = psutil.Process()
        create_time = p.create_time()
        return datetime.now().timestamp() - create_time
    except Exception:
        return 0.0


def get_memory_usage():
    try:
        mem = psutil.virtual_memory()
        return {"total": mem.total, "available": mem.available, "percent": mem.percent}
    except Exception:
        return {}


def get_cpu_usage():
    try:
        return psutil.cpu_percent(interval=None)
    except Exception:
        return 0.0


@router.get("/health")
async def health_check():
    """Public liveness probe for Render and the backend. No diagnostics."""
    return {"status": "healthy", "timestamp": datetime.now(timezone.utc).isoformat()}


@router.api_route("/health/ready", methods=["GET", "HEAD"])
async def readiness_check():
    payload = readiness_state.public_snapshot()
    status_code = 200 if payload["ready"] else 503
    return JSONResponse(status_code=status_code, content=payload)


@router.get("/health/detailed")
async def detailed_health():
    """API-key protected diagnostics. Storage failure marks the service unhealthy."""
    try:
        total, used, free = shutil.disk_usage(".")
        storage = {
            "healthy": True,
            "total_gb": total // (2**30),
            "free_gb": free // (2**30),
        }
    except Exception:
        storage = {"healthy": False}

    return {
        "status": "healthy" if storage["healthy"] else "unhealthy",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "checks": {"storage": storage},
        "metrics": {
            "uptime_seconds": get_uptime(),
            "memory": get_memory_usage(),
            "cpu_percent": get_cpu_usage(),
        },
    }
