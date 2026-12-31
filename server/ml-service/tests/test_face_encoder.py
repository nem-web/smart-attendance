"""Unit tests for FaceEncoder (#494)."""

from __future__ import annotations

import numpy as np

from app.ml.face_encoder import EMBEDDING_DIM, FaceEncoder, get_face_embedding


def _cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    return float(np.dot(a, b) / denom) if denom > 0 else 0.0


def test_face_encoder_dimensionality_and_normalization():
    encoder = FaceEncoder()
    img = np.full((112, 112, 3), 128, dtype=np.uint8)
    emb = encoder.encode_face(img)
    assert emb.shape == (EMBEDDING_DIM,)
    assert abs(float(np.linalg.norm(emb)) - 1.0) < 1e-5


def test_face_encoder_zero_image_safe():
    encoder = FaceEncoder()
    img = np.zeros((112, 112, 3), dtype=np.uint8)
    emb = encoder.encode_face(img)
    assert emb.shape == (EMBEDDING_DIM,)
    assert not np.isnan(emb).any()


def test_face_encoder_identical_vs_different_faces():
    encoder = FaceEncoder()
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
