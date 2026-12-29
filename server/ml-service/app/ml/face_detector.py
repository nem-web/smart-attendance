import os
import threading
import time
import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks import python
from mediapipe.tasks.python import vision

MIN_FACE_AREA_RATIO = 0.04
NUM_JITTERS = 3
WARMUP_IMAGE_SIZE = 160

# Use absolute path resolution to ensure it works in Docker and all environments
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
model_path = os.path.join(BASE_DIR, "blaze_face_short_range.tflite")

# Lazy-initialized detector — guarded by a lock so concurrent requests or
# startup warm-up never allocate duplicate model instances in memory.
_detector = None
_detector_lock = threading.Lock()


def _check_model_exists():
    """Check if the model file exists before attempting to load it."""
    if not os.path.exists(model_path):
        raise FileNotFoundError(
            f"Model file not found: {model_path}. "
            "Please ensure the model file has been downloaded. "
            "Run 'python download_models.py' or check Docker volume mounts."
        )


def is_detector_loaded() -> bool:
    """Return True if the MediaPipe face detector singleton is initialized."""
    return _detector is not None


def _get_detector():
    global _detector
    if _detector is None:
        with _detector_lock:
            if _detector is None:
                # Check if model file exists before loading
                _check_model_exists()
                base_options = python.BaseOptions(model_asset_path=model_path)
                options = vision.FaceDetectorOptions(
                    base_options=base_options,
                    running_mode=vision.RunningMode.IMAGE,
                    min_detection_confidence=0.6,
                )
                _detector = vision.FaceDetector.create_from_options(options)
    return _detector


def warmup_detector() -> dict[str, float]:
    """Initialize the face detector and execute a single synthetic inference.

    Uses a tiny blank RGB buffer (no real user data) so MediaPipe allocates
    runtime buffers during startup instead of on the first attendance request.
    """
    total_start = time.perf_counter()

    load_start = time.perf_counter()
    detector = _get_detector()
    load_ms = (time.perf_counter() - load_start) * 1000.0

    warmup_start = time.perf_counter()
    blank_rgb = np.zeros((WARMUP_IMAGE_SIZE, WARMUP_IMAGE_SIZE, 3), dtype=np.uint8)
    mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=blank_rgb)
    detector.detect(mp_image)
    warmup_ms = (time.perf_counter() - warmup_start) * 1000.0

    total_ms = (time.perf_counter() - total_start) * 1000.0
    return {
        "load_ms": round(load_ms, 2),
        "warmup_ms": round(warmup_ms, 2),
        "total_ms": round(total_ms, 2),
    }


def detect_faces(image: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Detect faces in image. Expects RGB (e.g. from PIL Image.convert('RGB'))."""
    # API sends RGB from PIL; MediaPipe expects RGB — use as-is.
    if image.ndim == 2:
        image = cv2.cvtColor(image, cv2.COLOR_GRAY2RGB)

    # Create MediaPipe Image
    mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=image)

    # Detect faces
    result = _get_detector().detect(mp_image)

    if not result.detections:
        return []

    faces = []

    # Parse results - FaceDetector returns bounding box in pixels
    for detection in result.detections:
        bbox = detection.bounding_box
        x1 = bbox.origin_x
        y1 = bbox.origin_y
        w_box = bbox.width
        h_box = bbox.height

        x2 = x1 + w_box
        y2 = y1 + h_box

        # Ensure coordinates are within image bounds
        h, w = image.shape[:2]
        x1 = max(0, min(x1, w))
        y1 = max(0, min(y1, h))
        x2 = max(0, min(x2, w))
        y2 = max(0, min(y2, h))

        faces.append((y1, x2, y2, x1))

    return faces
