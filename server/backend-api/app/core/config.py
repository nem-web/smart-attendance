import logging
import os
from pathlib import Path
from urllib.parse import quote
from dotenv import load_dotenv
from pydantic_settings import BaseSettings
from typing import List

logger = logging.getLogger(__name__)

# Build paths inside the project like this: BASE_DIR / 'subdir'.
# config.py is in app/core/, so go up 2 levels to backend-api/
BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Load .env from backend-api/.env
load_dotenv(BASE_DIR / ".env")

APP_NAME = "Smart Attendance API"

# CORS origins (can override via env as comma-separated in production)
DEFAULT_ORIGINS = [
    "http://localhost:3000",
    "http://localhost:5173",
    "https://sa-gl.vercel.app",
    "https://studentcheck.vercel.app",
    "http://127.0.0.1:5173",
    "https://studentcheck-o25q.onrender.com",
    "https://smart-attendance-gsm7.onrender.com",
    "https://studentcheck-ml.onrender.com",
]

raw_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]

# 🚫 HARD FAIL if wildcard is used
if "*" in raw_origins:
    raise RuntimeError("CORS_ORIGINS must not contain '*' when credentials are enabled")

ORIGINS: List[str] = raw_origins or DEFAULT_ORIGINS


class Settings(BaseSettings):
    MONGO_URI: str = os.getenv("MONGO_URI", "mongodb://localhost:27017")
    JWT_SECRET: str = os.getenv("JWT_SECRET", "")
    JWT_ALGORITHM: str = "HS256"

    class Config:
        env_file = str(BASE_DIR / ".env")
        extra = "ignore"


settings = Settings()

if not settings.JWT_SECRET:
    raise RuntimeError(
        "JWT_SECRET environment variable is not set. "
        "Please set it in your .env file or environment variables."
    )

# SMTP_HOST = os.getenv("SMTP_HOST")
# SMTP_PORT = int(os.getenv("SMTP_PORT", 587))
# SMTP_USER = os.getenv("SMTP_USER")
# SMTP_PASS = os.getenv("SMTP_PASS")

BACKEND_BASE_URL = os.getenv("BACKEND_BASE_URL")


def build_verification_link(token: str) -> str | None:
    """Return the public email verification URL, or None if it cannot be built.

    Accepts a base URL with or without a trailing slash or the /api prefix.
    """
    base_url = (BACKEND_BASE_URL or "").strip().rstrip("/").removesuffix("/api")
    base_url = base_url.rstrip("/")
    if not base_url:
        logger.error(
            "BACKEND_BASE_URL is not set: verification emails cannot be sent. "
            "Set it to the public URL of this API, such as https://api.example.com"
        )
        return None
    return f"{base_url}/api/auth/verify-email?token={quote(token, safe='')}"


class BrevoSettings(BaseSettings):
    BREVO_API_KEY: str | None = os.getenv("BREVO_API_KEY")
    BREVO_SENDER_EMAIL: str | None = os.getenv("BREVO_SENDER_EMAIL")
    BREVO_SENDER_NAME: str | None = os.getenv("BREVO_SENDER_NAME")


brevo_settings = BrevoSettings()

# ML Service Configuration
ML_SERVICE_URL = os.getenv("ML_SERVICE_URL", "http://localhost:8001")
ML_SERVICE_TIMEOUT = float(os.getenv("ML_SERVICE_TIMEOUT", "30"))
ML_SERVICE_MAX_RETRIES = int(os.getenv("ML_SERVICE_MAX_RETRIES", "3"))
ML_API_KEY = os.getenv("ML_API_KEY")

# Rate Limiting Configuration
RATE_LIMIT_LOGIN = os.getenv("RATE_LIMIT_LOGIN", "10/minute")
RATE_LIMIT_REGISTER = os.getenv("RATE_LIMIT_REGISTER", "5/minute")
RATE_LIMIT_ATTENDANCE_MARK = os.getenv("RATE_LIMIT_ATTENDANCE_MARK", "30/minute")
RATE_LIMIT_VIDEO_PROCESS = os.getenv("RATE_LIMIT_VIDEO_PROCESS", "12/minute")
RATE_LIMIT_DEFAULT = os.getenv("RATE_LIMIT_DEFAULT", "100/minute")

# Video Attendance Processing Contract Configuration (#645)
VIDEO_MAX_FRAMES_PER_REQUEST = int(os.getenv("VIDEO_MAX_FRAMES_PER_REQUEST", "5"))
VIDEO_MAX_FRAME_BYTES = int(os.getenv("VIDEO_MAX_FRAME_BYTES", str(2 * 1024 * 1024)))
VIDEO_MAX_TOTAL_BYTES = int(os.getenv("VIDEO_MAX_TOTAL_BYTES", str(8 * 1024 * 1024)))
VIDEO_MAX_DURATION_MS = int(os.getenv("VIDEO_MAX_DURATION_MS", "15000"))
VIDEO_PROCESSING_TIMEOUT_SECONDS = float(
    os.getenv("VIDEO_PROCESSING_TIMEOUT_SECONDS", "15.0")
)
VIDEO_SESSION_TTL_MINUTES = int(os.getenv("VIDEO_SESSION_TTL_MINUTES", "180"))

# Trusted Proxies for X-Forwarded-For parsing
# Comma-separated list of IP addresses that are trusted proxies
TRUSTED_PROXIES = os.getenv("TRUSTED_PROXIES", "")

# ML Thresholds
ML_CONFIDENT_THRESHOLD = float(os.getenv("ML_CONFIDENT_THRESHOLD", "0.50"))
ML_UNCERTAIN_THRESHOLD = float(os.getenv("ML_UNCERTAIN_THRESHOLD", "0.60"))

# Security Audit HMAC Configuration
MIN_SECURITY_AUDIT_HMAC_KEY_LENGTH = 32
SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY = os.getenv(
    "SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY", ""
)
SECURITY_AUDIT_HMAC_KEY = os.getenv("SECURITY_AUDIT_HMAC_KEY", "")
SECURITY_AUDIT_HMAC_KEY_VERSION = os.getenv("SECURITY_AUDIT_HMAC_KEY_VERSION", "v1")
SECURITY_AUDIT_HMAC_PREVIOUS_KEYS = os.getenv("SECURITY_AUDIT_HMAC_PREVIOUS_KEYS", "")


def get_security_audit_config_status() -> dict:
    """Inspect required security-audit HMAC settings without exposing secrets."""
    missing: list[str] = []
    invalid: list[str] = []

    idem_key = (
        os.getenv("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY")
        or SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY
    )
    if not isinstance(idem_key, str) or not idem_key.strip():
        missing.append("SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY")
    elif len(idem_key.strip()) < MIN_SECURITY_AUDIT_HMAC_KEY_LENGTH:
        invalid.append(
            "SECURITY_AUDIT_IDEMPOTENCY_HMAC_KEY (min 32 characters required)"
        )

    hmac_key = os.getenv("SECURITY_AUDIT_HMAC_KEY") or SECURITY_AUDIT_HMAC_KEY
    if not isinstance(hmac_key, str) or not hmac_key.strip():
        missing.append("SECURITY_AUDIT_HMAC_KEY")
    elif len(hmac_key.strip()) < MIN_SECURITY_AUDIT_HMAC_KEY_LENGTH:
        invalid.append("SECURITY_AUDIT_HMAC_KEY (min 32 characters required)")

    key_version = (
        os.getenv("SECURITY_AUDIT_HMAC_KEY_VERSION")
        or SECURITY_AUDIT_HMAC_KEY_VERSION
        or ""
    )
    if not isinstance(key_version, str) or not key_version.strip():
        invalid.append("SECURITY_AUDIT_HMAC_KEY_VERSION (non-empty string required)")

    return {
        "configured": not missing and not invalid,
        "missing": missing,
        "invalid": invalid,
        "key_version": key_version.strip() if isinstance(key_version, str) else "",
    }


def ensure_security_audit_config_ready() -> dict:
    """Validate required security-audit configuration and raise if incomplete."""
    status = get_security_audit_config_status()
    if not status["configured"]:
        parts: list[str] = []
        if status["missing"]:
            parts.append(f"missing={', '.join(status['missing'])}")
        if status["invalid"]:
            parts.append(f"invalid={', '.join(status['invalid'])}")
        raise RuntimeError(
            "Security audit HMAC configuration is incomplete "
            f"({'; '.join(parts)}). Generate 32+ character keys "
            "(e.g. `openssl rand -hex 32`) before starting in production."
        )
    return status


CLOUDINARY_CLOUD_NAME = os.getenv("CLOUDINARY_CLOUD_NAME")
CLOUDINARY_API_KEY = os.getenv("CLOUDINARY_API_KEY")
CLOUDINARY_API_SECRET = os.getenv("CLOUDINARY_API_SECRET")

# Web Push (VAPID). Push stays off unless all three are set.
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY")
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY")
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT")
