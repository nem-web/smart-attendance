import asyncio
import httpx
import structlog
from typing import Optional, List, Dict, Any

from app.services.qr_fallback import ML_ERROR, ML_TIMEOUT, ML_UNAVAILABLE
from app.core.config import (
    ML_API_KEY,
    ML_SERVICE_MAX_RETRIES,
    ML_SERVICE_TIMEOUT,
    ML_SERVICE_URL,
)
from app.db.mongo import db
from app.middleware.correlation import get_security_correlation_id
from app.schemas.attendance_security_event import (
    MLEndpointId,
    SecurityActorType,
    SecurityEventCategory,
    SecurityEventCreate,
    SecurityEventMetadata,
    SecurityEventOutcome,
    SecurityEventType,
    SecurityReasonCode,
)
from app.services.security_audit import SecurityAuditError, append_security_event

logger = structlog.get_logger(__name__)

ML_AUDIT_WRITE_TIMEOUT_SECONDS = 1.0

_USER_INPUT_ML_ERROR_CODES = frozenset(
    {
        "NO_FACE_FOUND",
        "MULTIPLE_FACES_FOUND",
        "FACE_TOO_SMALL",
        "INVALID_IMAGE",
        "IMAGE_TOO_LARGE",
        "INVALID_FORMAT",
        "INVALID_DIMENSIONS",
    }
)

_ENDPOINT_MAP = {
    "/api/ml/encode-face": MLEndpointId.ENCODE_FACE,
    "/api/ml/detect-faces": MLEndpointId.DETECT_FACES,
    "/api/ml/batch-match": MLEndpointId.BATCH_MATCH,
}


def _resolve_ml_endpoint(endpoint: str) -> Optional[MLEndpointId]:
    return _ENDPOINT_MAP.get(endpoint)


async def _emit_ml_security_event(
    *,
    event_type: SecurityEventType,
    reason_code: SecurityReasonCode,
    endpoint: str,
    http_status: Optional[int] = None,
    timeout_ms: Optional[int] = None,
) -> None:
    """Best-effort emission of ML technical-failure events; never masks ML errors."""
    try:
        payload = SecurityEventCreate(
            event_type=event_type,
            category=SecurityEventCategory.TECHNICAL_FAILURE,
            outcome_status=SecurityEventOutcome.FAILED,
            reason_code=reason_code,
            source="ml_client",
            actor_type=SecurityActorType.SYSTEM,
            metadata=SecurityEventMetadata(
                ml_endpoint=_resolve_ml_endpoint(endpoint),
                http_status=http_status,
                timeout_ms=timeout_ms,
            ),
        )
        await asyncio.wait_for(
            append_security_event(db, payload),
            timeout=ML_AUDIT_WRITE_TIMEOUT_SECONDS,
        )
    except (asyncio.TimeoutError, SecurityAuditError, Exception) as exc:
        logger.warning(
            "ml_security_audit_failed",
            event_type=event_type.value,
            reason_code=reason_code.value,
            error_type=type(exc).__name__,
        )


class MLServiceError(RuntimeError):
    """The ML service gave no usable answer. Never raised for a face result."""

    def __init__(self, message: str, reason: str = ML_ERROR):
        super().__init__(message)
        self.reason = reason


class MLTimeoutError(MLServiceError):
    """Raised when an ML service request exceeds its timeout budget."""

    def __init__(self, message: str = "ML service request timed out"):
        super().__init__(message, ML_TIMEOUT)


class MLUnavailableError(MLServiceError):
    """Raised when the ML service is unreachable or misconfigured."""

    def __init__(self, message: str = "ML service is unavailable"):
        super().__init__(message, ML_UNAVAILABLE)


READINESS_TIMEOUT_SECONDS = 5.0


class MLClient:
    """HTTP client for communicating with ML Service"""

    def __init__(self):
        self.base_url = ML_SERVICE_URL
        self.api_key = ML_API_KEY
        self.timeout = ML_SERVICE_TIMEOUT
        self.max_retries = ML_SERVICE_MAX_RETRIES

        # Create httpx client with connection pooling.
        # Only attach API key header when configured.
        # Missing key is validated lazily.
        client_kwargs = {
            "base_url": self.base_url,
            "timeout": self.timeout,
            "limits": httpx.Limits(max_keepalive_connections=5, max_connections=10),
        }
        if self.api_key:
            client_kwargs["headers"] = {"X-API-Key": self.api_key}

        self.client = httpx.AsyncClient(**client_kwargs)

    def _ensure_ml_api_key_configured(self) -> None:
        """Fail only when ML functionality is actually invoked."""
        if not self.api_key:
            raise MLUnavailableError(
                "ML_API_KEY is not configured. "
                "Set ML_API_KEY to use ML-powered endpoints."
            )

    async def close(self):
        """Close the HTTP client"""
        await self.client.aclose()

    async def _make_request(
        self,
        method: str,
        endpoint: str,
        json_data: Optional[Dict] = None,
        retries: int = 0,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Make HTTP request to ML service with retry logic
        """
        try:
            self._ensure_ml_api_key_configured()
        except RuntimeError:
            await _emit_ml_security_event(
                event_type=SecurityEventType.ML_SERVICE_UNAVAILABLE,
                reason_code=SecurityReasonCode.ML_API_KEY_MISSING,
                endpoint=endpoint,
            )
            raise

        try:
            headers: Dict[str, str] = {}
            corr_id = get_security_correlation_id()
            if isinstance(corr_id, str) and corr_id:
                headers["X-Correlation-ID"] = corr_id

            request_kwargs: Dict[str, Any] = {
                "method": method,
                "url": endpoint,
                "json": json_data,
                "headers": headers or None,
            }
            if timeout is not None:
                request_kwargs["timeout"] = timeout

            response = await self.client.request(**request_kwargs)
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict) and data.get("success") is False:
                err_code = data.get("error_code")
                if err_code not in _USER_INPUT_ML_ERROR_CODES:
                    await _emit_ml_security_event(
                        event_type=SecurityEventType.ML_INFERENCE_FAILED,
                        reason_code=SecurityReasonCode.ML_INFERENCE_ERROR,
                        endpoint=endpoint,
                        http_status=response.status_code,
                    )
            return data

        except httpx.TimeoutException:
            if retries < self.max_retries:
                return await self._make_request(
                    method, endpoint, json_data, retries + 1, timeout=timeout
                )
            effective_timeout = timeout if timeout is not None else self.timeout
            bounded_timeout_ms = max(
                1, min(300000, int(float(effective_timeout) * 1000))
            )
            await _emit_ml_security_event(
                event_type=SecurityEventType.ML_TIMEOUT,
                reason_code=SecurityReasonCode.ML_TIMEOUT,
                endpoint=endpoint,
                timeout_ms=bounded_timeout_ms,
            )
            raise MLTimeoutError(f"ML Service timeout after {self.max_retries} retries")

        except httpx.HTTPStatusError as e:
            status_code = e.response.status_code
            gateway_down = status_code in (502, 503, 504)
            if gateway_down:
                await _emit_ml_security_event(
                    event_type=SecurityEventType.ML_SERVICE_UNAVAILABLE,
                    reason_code=SecurityReasonCode.ML_UNAVAILABLE,
                    endpoint=endpoint,
                    http_status=status_code,
                )
                raise MLUnavailableError(f"ML Service error: {status_code}")
            if status_code >= 500:
                await _emit_ml_security_event(
                    event_type=SecurityEventType.ML_INFERENCE_FAILED,
                    reason_code=SecurityReasonCode.ML_INFERENCE_ERROR,
                    endpoint=endpoint,
                    http_status=status_code,
                )
            raise MLServiceError(f"ML Service error: {status_code}", ML_ERROR)

        except Exception as e:
            if retries < self.max_retries:
                return await self._make_request(
                    method, endpoint, json_data, retries + 1, timeout=timeout
                )
            await _emit_ml_security_event(
                event_type=SecurityEventType.ML_SERVICE_UNAVAILABLE,
                reason_code=SecurityReasonCode.ML_UNAVAILABLE,
                endpoint=endpoint,
            )
            if isinstance(e, httpx.TransportError):
                raise MLUnavailableError(
                    f"ML Service communication error: {type(e).__name__}"
                )
            raise MLServiceError(
                f"ML Service communication error: {type(e).__name__}",
                ML_ERROR,
            )

    async def encode_face(
        self,
        image_base64: str,
        validate_single: bool = True,
        min_face_area_ratio: float = 0.05,
        num_jitters: int = 5,
    ) -> Dict[str, Any]:
        """
        Encode a single face from an image

        Returns:
            {
                "success": bool,
                "embedding": List[float],
                "face_location": {...},
                "metadata": {...},
                "error": str (optional)
            }
        """
        request_data = {
            "image_base64": image_base64,
            "validate_single": validate_single,
            "min_face_area_ratio": min_face_area_ratio,
            "num_jitters": num_jitters,
        }

        return await self._make_request("POST", "/api/ml/encode-face", request_data)

    async def detect_faces(
        self,
        image_base64: str,
        min_face_area_ratio: float = 0.04,
        num_jitters: int = 3,
        model: str = "hog",
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Detect multiple faces from an image

        Returns:
            {
                "success": bool,
                "faces": [{
                    "embedding": List[float],
                    "location": {...},
                    "face_area_ratio": float
                }],
                "count": int,
                "metadata": {...}
            }
        """
        request_data = {
            "image_base64": image_base64,
            "min_face_area_ratio": min_face_area_ratio,
            "num_jitters": num_jitters,
            "model": model,
        }

        return await self._make_request(
            "POST", "/api/ml/detect-faces", request_data, timeout=timeout
        )

    async def match_faces(
        self,
        query_embedding: List[float],
        candidate_embeddings: List[Dict[str, Any]],
        threshold: float = 0.6,
        return_all_distances: bool = False,
    ) -> Dict[str, Any]:
        """
        Match a face embedding against candidate embeddings

        candidate_embeddings format: [
            {
                "student_id": str,
                "embeddings": [[float], [float], ...]
            },
            ...
        ]

        Returns:
            {
                "success": bool,
                "match": {
                    "student_id": str,
                    "distance": float,
                    "confidence": float,
                    "status": str
                },
                "all_distances": [...] (optional)
            }
        """
        request_data = {
            "query_embedding": query_embedding,
            "candidate_embeddings": candidate_embeddings,
            "threshold": threshold,
            "return_all_distances": return_all_distances,
        }

        return await self._make_request("POST", "/api/ml/match-faces", request_data)

    async def batch_match(
        self,
        detected_faces: List[Dict[str, Any]],
        candidate_embeddings: List[Dict[str, Any]],
        confident_threshold: float = 0.50,
        uncertain_threshold: float = 0.60,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Match multiple detected faces against candidate embeddings

        detected_faces format: [
            {"embedding": [float, ...]},
            ...
        ]

        candidate_embeddings format: [
            {
                "student_id": str,
                "embeddings": [[float], [float], ...]
            },
            ...
        ]

        Returns:
            {
                "success": bool,
                "matches": [{
                    "face_index": int,
                    "student_id": str or None,
                    "distance": float,
                    "status": str  # "present" or "unknown"
                }]
            }
        """
        request_data = {
            "detected_faces": detected_faces,
            "candidate_embeddings": candidate_embeddings,
            "confident_threshold": confident_threshold,
            "uncertain_threshold": uncertain_threshold,
        }

        return await self._make_request(
            "POST", "/api/ml/batch-match", request_data, timeout=timeout
        )

    async def readiness_failure(self) -> Optional[str]:
        """Return why faces cannot be processed now, or None if the service is ready.

        Makes one short request, because a teacher is waiting for the answer.
        """
        if not self.api_key:
            return ML_UNAVAILABLE
        try:
            response = await self.client.get(
                "/health/ready", timeout=READINESS_TIMEOUT_SECONDS
            )
        except httpx.TimeoutException:
            return ML_TIMEOUT
        except httpx.HTTPError:
            return ML_UNAVAILABLE
        return None if response.status_code == 200 else ML_UNAVAILABLE

    async def health_check(self) -> Dict[str, Any]:
        """
        Check ML service health

        Returns:
            {
                "status": str,
                "service": str,
                "version": str,
                "models_loaded": bool,
                "uptime_seconds": float
            }
        """
        return await self._make_request("GET", "/health")


# Global ML client instance
ml_client = MLClient()
