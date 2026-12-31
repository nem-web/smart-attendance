from fastapi import APIRouter
from datetime import datetime, timezone
import psutil
import shutil
from app.core.config import get_security_audit_config_status
from app.db.mongo import client
import httpx
import os

router = APIRouter()


async def check_database():
    try:
        # The is_master command is cheap and fast
        await client.admin.command("ping")
        return {"status": "healthy", "healthy": True}
    except Exception as e:
        return {"status": "unhealthy", "healthy": False, "error": str(e)}


async def check_ml_service():
    ml_url = os.getenv("ML_SERVICE_URL", "http://localhost:8001")
    try:
        async with httpx.AsyncClient(timeout=3.0) as http_client:
            response = await http_client.get(f"{ml_url}/health")
            if response.status_code == 200:
                return {"status": "healthy", "healthy": True}
            return {
                "status": "unhealthy",
                "healthy": False,
                "code": response.status_code,
            }
    except Exception as e:
        # It's okay if ML service is down for the API to stay up, but we report it
        return {"status": "unhealthy", "healthy": False, "error": str(e)}


async def check_storage():
    try:
        # Check disk usage of the current working directory
        total, used, free = shutil.disk_usage(".")
        return {
            "status": "healthy",
            "healthy": True,
            "total_gb": total // (2**30),
            "free_gb": free // (2**30),
        }
    except Exception as e:
        return {"status": "unhealthy", "healthy": False, "error": str(e)}


def get_uptime():
    # Placeholder for simplicity, or use process creation time
    p = psutil.Process()
    create_time = p.create_time()
    return datetime.now().timestamp() - create_time


def get_memory_usage():
    mem = psutil.virtual_memory()
    return {"total": mem.total, "available": mem.available, "percent": mem.percent}


def get_cpu_usage():
    return psutil.cpu_percent(interval=None)


def check_security_audit_config():
    status = get_security_audit_config_status()
    if status["configured"]:
        return {
            "status": "healthy",
            "healthy": True,
            "key_version": status["key_version"],
        }
    return {
        "status": "unhealthy",
        "healthy": False,
        "missing": status["missing"],
        "invalid": status["invalid"],
    }


@router.get("/health")
async def health_check():
    return {"status": "healthy", "timestamp": datetime.now(timezone.utc).isoformat()}


@router.get("/health/detailed")
async def detailed_health():
    db_status = await check_database()
    ml_status = await check_ml_service()
    ml_status["scope"] = "reachability"
    storage_status = await check_storage()
    audit_status = check_security_audit_config()

    checks = {
        "database": db_status,
        "ml_service": ml_status,
        "storage": storage_status,
        "security_audit": audit_status,
    }

    # In non-production dev/CI environments, report security_audit status without
    # failing overall reachability health unless ENVIRONMENT=production.
    required_checks = [db_status, ml_status, storage_status]
    if os.getenv("ENVIRONMENT", "").lower() == "production":
        required_checks.append(audit_status)
    is_healthy = all(c.get("healthy", False) for c in required_checks)

    return {
        "status": "healthy" if is_healthy else "unhealthy",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "checks": checks,
        "metrics": {
            "uptime_seconds": get_uptime(),
            "memory": get_memory_usage(),
            "cpu_percent": get_cpu_usage(),
        },
    }
