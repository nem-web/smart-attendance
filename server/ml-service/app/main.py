import asyncio
import hmac
import os
import time
from contextlib import asynccontextmanager
from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import sentry_sdk
from sentry_sdk.integrations.fastapi import FastApiIntegration
import structlog

from app.core.config import settings
from app.core.readiness import readiness_state
from app.api.routes.face_recognition import router as ml_router
from app.core.security import verify_api_key
from app.ml.face_detector import warmup_detector

# New Imports
from prometheus_fastapi_instrumentator import Instrumentator
from .core.logging import setup_logging
from .core.error_handlers import (
    smart_attendance_exception_handler,
    generic_exception_handler,
)
from .core.exceptions import SmartAttendanceException
from .middleware.correlation import CorrelationIdMiddleware
from .middleware.timing import TimingMiddleware

from .api.routes.health import router as health_router

setup_logging(service_name=settings.SERVICE_NAME)
logger = structlog.get_logger()

if SENTRY_DSN := os.getenv("SENTRY_DSN"):
    sentry_sdk.init(
        dsn=SENTRY_DSN,
        environment=os.getenv("ENVIRONMENT", "development"),
        traces_sample_rate=0.1,
        integrations=[FastApiIntegration()],
    )

# Track service start time
service_start_time = time.time()

# Health checks and the frontend call these without an API key
PUBLIC_ROUTES = {"/health": ("GET",), "/health/ready": ("GET", "HEAD")}


def _get_warmup_timeout_seconds() -> float:
    raw = os.getenv("ML_WARMUP_TIMEOUT_SECONDS", "30")
    try:
        value = float(raw)
        return value if value > 0 else 30.0
    except ValueError:
        return 30.0


async def _run_model_warmup() -> None:
    """Run bounded model initialization and synthetic warm-up.

    Readiness remains false until warm-up succeeds. Failures are logged
    internally with error type only and never exposed publicly.
    """
    timeout_seconds = _get_warmup_timeout_seconds()
    readiness_state.mark_warming_up()
    logger.info("ml_warmup_started", timeout_seconds=timeout_seconds)
    try:
        timings = await asyncio.wait_for(
            asyncio.to_thread(warmup_detector),
            timeout=timeout_seconds,
        )
        readiness_state.mark_ready(
            load_ms=timings.get("load_ms", 0.0),
            warmup_ms=timings.get("warmup_ms", 0.0),
            total_ms=timings.get("total_ms", 0.0),
        )
        logger.info("ml_warmup_succeeded", **timings)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        error_type = type(exc).__name__
        readiness_state.mark_failed(error_type=error_type)
        logger.error("ml_warmup_failed", error_type=error_type)


def create_app() -> FastAPI:
    """Create and configure the ML Service FastAPI application"""

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        readiness_state.reset()
        warmup_task = asyncio.create_task(_run_model_warmup())
        try:
            yield
        finally:
            if not warmup_task.done():
                warmup_task.cancel()
                try:
                    await warmup_task
                except asyncio.CancelledError:
                    pass

    app = FastAPI(
        title=settings.SERVICE_NAME,
        version=settings.SERVICE_VERSION,
        description="Machine Learning Service for Face Recognition",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def enforce_api_key(request: Request, call_next):
        if request.method in PUBLIC_ROUTES.get(request.scope["path"], ()):
            return await call_next(request)

        api_key = request.headers.get("X-API-Key")
        if not api_key:
            return JSONResponse(
                status_code=401,
                content={"detail": "X-API-Key header is missing"},
                headers={"WWW-Authenticate": "Api-Key"},
            )
        if not hmac.compare_digest(
            api_key.encode("utf-8"),
            settings.ML_API_KEY.encode("utf-8"),
        ):
            return JSONResponse(
                status_code=401,
                content={"detail": "Invalid API key"},
                headers={"WWW-Authenticate": "Api-Key"},
            )
        return await call_next(request)

    # Middleware
    app.add_middleware(CorrelationIdMiddleware)
    app.add_middleware(TimingMiddleware)

    # CORS middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,  # Allow all for ML service
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Exception Handlers
    app.add_exception_handler(
        SmartAttendanceException, smart_attendance_exception_handler
    )
    app.add_exception_handler(Exception, generic_exception_handler)

    # Include routers
    app.include_router(ml_router)
    app.include_router(health_router, tags=["Health"])

    return app


app = create_app()

# Instrumentator
Instrumentator().instrument(app).expose(app)


@app.get("/", tags=["Root"], dependencies=[Depends(verify_api_key)])
async def root():
    """Root endpoint"""
    return {
        "service": settings.SERVICE_NAME,
        "version": settings.SERVICE_VERSION,
        "status": "running",
    }


# Run the service
if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=True,
        log_level=settings.LOG_LEVEL,
    )
