"""Unit tests for FaceEncoder (#494)."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from app.ml.face_encoder import EMBEDDING_DIM, FaceEncoder, get_face_embedding
from app.ml.face_matcher import cosine_similarity


def _cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(np.dot(a, b) / denom) if denom > 0 else 0.0


def _fallback_encoder() -> FaceEncoder:
    encoder = FaceEncoder()
    encoder._backend = None
    return encoder


def test_face_encoder_dimensionality_and_normalization():
    encoder = _fallback_encoder()
    img = np.full((112, 112, 3), 128, dtype=np.uint8)
    emb = encoder.encode_face(img)
    assert emb.shape == (EMBEDDING_DIM,)
    assert abs(float(np.linalg.norm(emb)) - 1.0) < 1e-5


def test_face_encoder_zero_image_safe():
    encoder = _fallback_encoder()
    img = np.zeros((112, 112, 3), dtype=np.uint8)
    emb = encoder.encode_face(img)
    assert emb.shape == (EMBEDDING_DIM,)
    assert not np.isnan(emb).any()


def test_face_encoder_identical_vs_different_faces():
    encoder = _fallback_encoder()
    rng = np.random.default_rng(42)
    face_a = rng.integers(50, 200, size=(112, 112, 3), dtype=np.uint8)
    face_b = rng.integers(0, 255, size=(112, 112, 3), dtype=np.uint8)
    face_b[:56, :] = 10
    face_b[56:, :] = 240

    emb_a1 = encoder.encode_face(face_a)
    emb_a2 = encoder.encode_face(face_a.copy())
    emb_b = encoder.encode_face(face_b)

    assert _cosine_similarity(emb_a1, emb_a2) > 0.999
    assert _cosine_similarity(emb_a1, emb_b) < 0.99
    assert len(get_face_embedding(face_a)) == EMBEDDING_DIM


def test_face_encoder_learned_backend_success_and_fail_closed():
    encoder = _fallback_encoder()
    learned_vec = np.ones(EMBEDDING_DIM, dtype=np.float32) * 2.0

    class _StubApp:
        def __init__(self, faces):
            self._faces = faces

        def get(self, _image):
            return self._faces

    encoder._backend = (
        "insightface",
        _StubApp([SimpleNamespace(embedding=learned_vec)]),
    )
    img = np.full((112, 112, 3), 128, dtype=np.uint8)
    emb = encoder.encode_face(img)
    assert emb.shape == (EMBEDDING_DIM,)
    assert abs(float(np.linalg.norm(emb)) - 1.0) < 1e-5

    # When learned backend detects no face, it must fail closed (not fall back)
    encoder._backend = ("insightface", _StubApp([]))
    with pytest.raises(ValueError, match="failed to detect a face"):
        encoder.encode_face(img)


def test_cosine_similarity_handles_legacy_dimension_mismatch():
    vec_512 = np.ones(512, dtype=np.float32)
    vec_9216 = np.ones(9216, dtype=np.float32)
    assert cosine_similarity(vec_512, vec_9216) == 0.0
