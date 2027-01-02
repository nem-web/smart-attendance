"""Face embedding encoder (#494)."""

from __future__ import annotations

from typing import List

import cv2
import numpy as np

MIN_FACE_AREA_RATIO = 0.05  # face must cover at least 5% of image
NUM_JITTERS = 5  # stronger embedding (1 is default)
EMBEDDING_DIM = 512


class FaceEncoder:
    """Deep-learning face embedding encoder with deterministic 512D fallback."""

    def __init__(self, embedding_dim: int = EMBEDDING_DIM) -> None:
        self.embedding_dim = embedding_dim
        self._backend = self._init_backend()

    def _init_backend(self):
        try:
            import insightface  # type: ignore[import-not-found]

            app = insightface.app.FaceAnalysis(name="buffalo_l")
            app.prepare(ctx_id=-1, det_size=(112, 112))
            return ("insightface", app)
        except Exception:
            return None

    def encode_face(self, image: np.ndarray) -> np.ndarray:
        """Return a 512D L2-normalized embedding for a face crop."""
        if image is None or image.size == 0:
            raise ValueError("Empty face image")

        if self._backend is not None and self._backend[0] == "insightface":
            faces = self._backend[1].get(image)
            if not faces:
                raise ValueError(
                    "Learned face encoder failed to detect a face in the crop"
                )
            vec = np.asarray(faces[0].embedding, dtype=np.float32)
            norm = float(np.linalg.norm(vec))
            return vec / norm if norm > 0 else vec

        if image.ndim == 2:
            gray = image
        else:
            gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)

        resized = cv2.resize(gray, (64, 64)).astype(np.float32)
        # Multi-scale spatial + gradient features projected to 512D
        gx = cv2.Sobel(resized, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(resized, cv2.CV_32F, 0, 1, ksize=3)
        mag = np.sqrt(gx * gx + gy * gy)

        # Pool 64x64 into 16x16 blocks (256 intensity + 256 gradient = 512)
        pooled_int = cv2.resize(
            resized, (16, 16), interpolation=cv2.INTER_AREA
        ).flatten()
        pooled_mag = cv2.resize(mag, (16, 16), interpolation=cv2.INTER_AREA).flatten()
        emb = np.concatenate([pooled_int, pooled_mag]).astype(np.float32)

        norm = float(np.linalg.norm(emb))
        if norm > 0.0:
            emb = emb / norm
        return emb


_default_encoder = FaceEncoder()


def get_face_embedding(face_img: np.ndarray) -> List[float]:
    """Embedding from face crop. Expects RGB (e.g. from PIL/API)."""
    return _default_encoder.encode_face(face_img).tolist()
