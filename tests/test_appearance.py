import numpy as np

from pipeline.appearance import (
    DESCRIPTOR_DIM,
    ColorPatchEmbedder,
    available_osnet_checkpoint,
    build_embedder,
    cosine_similarity,
)


def solid(color, h=96, w=48):
    return np.full((h, w, 3), color, dtype=np.uint8)


def test_descriptor_is_fixed_length_and_normalised():
    embedder = ColorPatchEmbedder()
    vec = np.asarray(embedder.embed_bgr(solid((0, 0, 200))), dtype="float32")
    assert vec.shape == (DESCRIPTOR_DIM,)
    assert abs(float(np.linalg.norm(vec)) - 1.0) < 1e-5
    assert embedder.name == "color-patch-v1"


def test_descriptor_is_deterministic_and_colour_aware():
    embedder = ColorPatchEmbedder()
    red = solid((0, 0, 220))
    blue = solid((220, 0, 0))
    assert embedder.embed_bgr(red) == embedder.embed_bgr(red)
    assert cosine_similarity(embedder.embed_bgr(red), embedder.embed_bgr(red)) > 0.999
    assert cosine_similarity(embedder.embed_bgr(red), embedder.embed_bgr(blue)) < 0.9


def test_embed_many_and_empty_input():
    embedder = ColorPatchEmbedder()
    batch = embedder.embed_many([solid((0, 0, 200)), solid((200, 0, 0))])
    assert batch.shape == (2, DESCRIPTOR_DIM)
    assert embedder.embed_many([]).shape == (0, DESCRIPTOR_DIM)


def test_auto_backend_falls_back_to_cpu_descriptor(monkeypatch):
    import pipeline.appearance as appearance

    monkeypatch.setattr(appearance, "available_osnet_checkpoint", lambda: False)
    embedder = build_embedder("auto")
    assert embedder.name == "color-patch-v1"


def test_checkpoint_probe_is_boolean():
    assert isinstance(available_osnet_checkpoint(), bool)


def test_cosine_similarity_guards_empty_and_mismatched_vectors():
    assert cosine_similarity([], []) == 0.0
    assert cosine_similarity([1, 0], [1, 0, 0]) == 0.0
    assert cosine_similarity([1, 0], [1, 0]) == 1.0
