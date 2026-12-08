import numpy as np

from pipeline.siglip_search import SearchIndex, SearchItem, cosine


class FakeEmbedder:
    def embed_text(self, query):
        q = query.lower()
        if "cab" in q or "car" in q:
            return np.array([0.0, 1.0, 0.0], dtype="float32")
        return np.array([1.0, 0.0, 0.0], dtype="float32")


def _index():
    idx = SearchIndex(
        [
            SearchItem("a", "a", "cam-a", "shinjuku", "person", 1.0, 35.69, 139.70, "crops/a.jpg", [1.0, 0.0, 0.0]),
            SearchItem("b", "b", "cam-b", "shinjuku", "car", 2.0, 35.69, 139.70, "crops/b.jpg", [0.0, 1.0, 0.0]),
            SearchItem("c", "c", "cam-c", "shibuya", "person", 3.0, 35.66, 139.69, "crops/c.jpg", [0.9, 0.1, 0.0]),
        ]
    )
    idx._embedder = FakeEmbedder()
    return idx


def test_text_query_ranks_matching_embedding():
    idx = _index()
    res = idx.search("yellow cab", k=2)
    # A vehicle query must not rank pedestrians: the class gate is exact.
    assert [r["track_id"] for r in res] == ["b"]
    res = idx.search("person", k=2)
    assert [r["track_id"] for r in res][:2] == ["a", "c"]
    assert res[0]["score"] > res[1]["score"]
    assert res[0]["match_reasons"]


def test_cluster_filter_and_limit():
    idx = _index()
    res = idx.search("person", k=10, cluster="shibuya")
    assert len(res) == 1
    assert res[0]["track_id"] == "c"
    assert len(idx.search("person", k=1)) == 1


def test_save_load_roundtrip(tmp_path):
    idx = _index()
    p = tmp_path / "index.json"
    idx.save(p)
    loaded = SearchIndex.load(p)
    loaded._embedder = FakeEmbedder()
    res = loaded.search("person", k=3)
    assert [r["track_id"] for r in res][:2] == ["a", "c"]
    assert loaded.items[1].class_name == "car"


def test_cosine():
    assert cosine([1, 0], [1, 0]) == 1.0
    assert abs(cosine([1, 0], [0, 1])) < 1e-9
