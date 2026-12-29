"""Regression tests for ML service model readiness and bounded warm-up."""

import threading
import time
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import pytest

from app.core.config import settings
from app.core.readiness import ModelReadinessState, readiness_state
import app.main as main_module
from app.ml import face_detector


@pytest.fixture(autouse=True)
def reset_readiness():
    readiness_state.reset()
    yield
    readiness_state.reset()


def test_readiness_state_lifecycle_and_sanitization():
    state = ModelReadinessState()
    assert state.is_ready() is False

    snap = state.public_snapshot()
    assert snap["status"] == "not_ready"
    assert snap["ready"] is False
    assert snap["phase"] == "starting"

    state.mark_warming_up()
    assert state.is_ready() is False
    assert state.public_snapshot()["phase"] == "warming_up"

    state.mark_ready(load_ms=12.345, warmup_ms=4.567, total_ms=16.912)
    assert state.is_ready() is True
    ready_snap = state.public_snapshot()
    assert ready_snap["status"] == "ready"
    assert ready_snap["ready"] is True
    assert ready_snap["phase"] == "ready"
    assert state.internal_metrics()["total_ms"] == 16.91

    state.mark_failed(error_type="FileNotFoundError:/secret/path/model.tflite")
    assert state.is_ready() is False
    failed_snap = state.public_snapshot()
    assert failed_snap["status"] == "not_ready"
    assert failed_snap["ready"] is False
    assert failed_snap["phase"] == "failed"
    assert "model.tflite" not in str(failed_snap)
    assert "secret" not in str(failed_snap)
    assert "error_type" not in failed_snap


def test_readiness_endpoint_is_accessible_without_api_key_and_reports_503_before_ready():
    client = TestClient(main_module.app)

    response = client.get("/health/ready")
    assert response.status_code == 503
    data = response.json()
    assert data["status"] == "not_ready"
    assert data["ready"] is False
    assert data["phase"] == "starting"
    assert "timestamp" in data
    assert set(data.keys()) == {"status", "ready", "phase", "timestamp"}

    # Protected endpoints still reject missing API keys.
    assert (
        client.post("/api/ml/detect-faces", json={"image_base64": "abc"}).status_code
        == 401
    )
    assert client.get("/").status_code == 401


def test_readiness_endpoint_returns_200_only_after_ready():
    client = TestClient(main_module.app)

    readiness_state.mark_warming_up()
    warming = client.get("/health/ready")
    assert warming.status_code == 503
    assert warming.json()["phase"] == "warming_up"

    readiness_state.mark_ready(load_ms=10.0, warmup_ms=5.0, total_ms=15.0)
    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"
    assert ready.json()["ready"] is True
    assert ready.json()["phase"] == "ready"

    # HEAD requests are also allowed without an API key.
    head_resp = client.head("/health/ready")
    assert head_resp.status_code == 200


def test_lifespan_warmup_transitions_to_ready_and_keeps_false_until_complete():
    entered = threading.Event()
    proceed = threading.Event()

    def slow_warmup():
        entered.set()
        proceed.wait(timeout=5)
        return {"load_ms": 11.0, "warmup_ms": 4.0, "total_ms": 15.0}

    with patch.object(main_module, "warmup_detector", side_effect=slow_warmup):
        test_app = main_module.create_app()
        with TestClient(test_app) as client:
            assert entered.wait(timeout=2)
            # While warm-up is still executing, readiness MUST stay false (503).
            during = client.get("/health/ready")
            assert during.status_code == 503
            assert during.json()["ready"] is False
            assert during.json()["phase"] == "warming_up"

            proceed.set()
            deadline = time.monotonic() + 2.0
            final = None
            while time.monotonic() < deadline:
                resp = client.get("/health/ready")
                if resp.status_code == 200:
                    final = resp
                    break
                time.sleep(0.02)

            assert final is not None
            assert final.json()["ready"] is True
            assert final.json()["status"] == "ready"


def test_lifespan_warmup_failure_does_not_leak_sensitive_diagnostics():
    secret_msg = "/private/models/blaze_face_short_range.tflite key=super-secret-value"

    def failing_warmup():
        raise FileNotFoundError(secret_msg)

    with (
        patch.object(main_module, "warmup_detector", side_effect=failing_warmup),
        patch.object(main_module.logger, "error") as mock_error,
    ):
        test_app = main_module.create_app()
        with TestClient(test_app) as client:
            deadline = time.monotonic() + 2.0
            resp = None
            while time.monotonic() < deadline:
                current = client.get("/health/ready")
                if current.json()["phase"] == "failed":
                    resp = current
                    break
                time.sleep(0.02)

            assert resp is not None
            assert resp.status_code == 503
            body = resp.json()
            assert body["status"] == "not_ready"
            assert body["ready"] is False
            assert body["phase"] == "failed"
            assert "super-secret-value" not in resp.text
            assert "blaze_face_short_range" not in resp.text
            assert "/private/models" not in resp.text
            mock_error.assert_called_with(
                "ml_warmup_failed", error_type="FileNotFoundError"
            )


def test_lifespan_warmup_timeout_marks_failed(monkeypatch):
    monkeypatch.setenv("ML_WARMUP_TIMEOUT_SECONDS", "0.05")

    def hanging_warmup():
        time.sleep(0.5)
        return {"load_ms": 0.0, "warmup_ms": 0.0, "total_ms": 500.0}

    with patch.object(main_module, "warmup_detector", side_effect=hanging_warmup):
        test_app = main_module.create_app()
        with TestClient(test_app) as client:
            deadline = time.monotonic() + 2.0
            resp = None
            while time.monotonic() < deadline:
                current = client.get("/health/ready")
                if current.json()["phase"] == "failed":
                    resp = current
                    break
                time.sleep(0.02)

            assert resp is not None
            assert resp.status_code == 503
            assert resp.json()["phase"] == "failed"
            assert readiness_state.internal_metrics()["error_type"] == "TimeoutError"


def test_warmup_detector_initializes_once_and_runs_synthetic_inference():
    mock_detector = Mock()
    mock_detector.detect.return_value = Mock(detections=[])

    with (
        patch.object(face_detector, "_detector", None),
        patch.object(face_detector, "_check_model_exists") as mock_check,
        patch.object(
            face_detector.vision.FaceDetector,
            "create_from_options",
            return_value=mock_detector,
        ) as mock_create,
    ):
        first_timings = face_detector.warmup_detector()
        second_timings = face_detector.warmup_detector()

        assert mock_check.call_count == 1
        assert mock_create.call_count == 1
        assert mock_detector.detect.call_count == 2
        assert face_detector.is_detector_loaded() is True
        assert set(first_timings.keys()) == {"load_ms", "warmup_ms", "total_ms"}
        assert first_timings["total_ms"] >= 0
        assert second_timings["total_ms"] >= 0


def test_protected_root_still_works_with_valid_api_key():
    client = TestClient(main_module.app)
    resp = client.get("/", headers={"X-API-KEY": settings.API_KEY})
    assert resp.status_code == 200
    assert resp.json()["status"] == "running"



@pytest.fixture
def cors_client(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv(
        "CORS_ORIGINS",
        "https://studentcheck.vercel.app,http://localhost:5173",
    )

    cors_settings = Settings(_env_file=None)
    monkeypatch.setattr(main_module, "settings", cors_settings)

    return TestClient(main_module.create_app())


def test_comma_separated_cors_origins(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv(
        "CORS_ORIGINS",
        "https://studentcheck.vercel.app, http://localhost:5173",
    )

    assert Settings(_env_file=None).cors_origins_list == [
        "https://studentcheck.vercel.app",
        "http://localhost:5173",
    ]


def test_not_ready_response_includes_cors_header(cors_client):
    origin = "https://studentcheck.vercel.app"

    response = cors_client.get(
        "/health/ready",
        headers={"Origin": origin},
    )

    assert response.status_code == 503
    assert response.headers["access-control-allow-origin"] == origin


def test_cors_preflight_allows_frontend(cors_client):
    origin = "https://studentcheck.vercel.app"

    response = cors_client.options(
        "/health/ready",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin


def test_cors_rejects_unapproved_origin(cors_client):
    response = cors_client.get(
        "/health/ready",
        headers={"Origin": "https://untrusted.example"},
    )

    assert "access-control-allow-origin" not in response.headers

    
def test_ready_response_includes_cors_header(cors_client):
    origin = "https://studentcheck.vercel.app"

    readiness_state.mark_warming_up()
    readiness_state.mark_ready(
        load_ms=10.0,
        warmup_ms=5.0,
        total_ms=15.0,
    )

    response = cors_client.get(
        "/health/ready",
        headers={"Origin": origin},
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin