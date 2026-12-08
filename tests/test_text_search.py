import numpy as np

from pipeline.text_search import (
    color_score,
    describe_attributes,
    parse_query,
    rank_by_attributes,
    rank_items,
)


def crop(top_bgr, bottom_bgr=None, h=96, w=48):
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[: h // 2] = top_bgr
    img[h // 2 :] = bottom_bgr if bottom_bgr is not None else top_bgr
    return img


def item(track_id, class_name, attrs, *, cluster="test", embedding=None):
    return {
        "track_id": track_id,
        "entity_id": track_id,
        "camera_id": "cam",
        "cluster": cluster,
        "class_name": class_name,
        "t": 1.0,
        "timestamp": 1.0,
        "lat": 35.0,
        "lon": 139.0,
        "crop": f"crops/{track_id}.jpg",
        "attrs": attrs,
        "confidence": 0.8,
        "embedding": embedding or [],
    }


def test_parse_query_colours_classes_and_accessories():
    spec = parse_query("person with a red jacket and a backpack")
    assert "person" in spec.classes
    assert "red" in spec.colors
    assert "backpack" in spec.accessories

    spec = parse_query("yellow cab")
    assert "vehicle" in spec.classes
    assert "yellow" in spec.colors

    spec = parse_query("white delivery truck")
    assert "vehicle" in spec.classes
    assert "white" in spec.colors


def test_parse_query_uses_word_boundaries():
    # "scarlet" is a colour, not a car; "carpet" is not a cab.
    spec = parse_query("scarlet carpet")
    assert "red" in spec.colors
    assert "vehicle" not in spec.classes


def test_describe_attributes_measures_dominant_colours():
    red = describe_attributes(crop((0, 0, 220), (0, 0, 220)))
    white = describe_attributes(crop((245, 245, 245)))
    black = describe_attributes(crop((10, 10, 10)))
    assert "red" in red["dominant"]
    assert "white" in white["dominant"]
    assert "black" in black["dominant"]
    assert red["brightness"] > 0.1
    assert round(red["aspect"], 1) == 0.5


def test_color_score_reads_fraction():
    attrs = describe_attributes(crop((0, 0, 220)))
    assert color_score(attrs, "red") > 0.5
    assert color_score(attrs, "blue") == 0.0
    assert color_score({}, "red") == 0.0


def test_rank_by_attributes_prefers_requested_colour_and_class():
    red_person = item("red", "person", describe_attributes(crop((0, 0, 220))))
    blue_person = item("blue", "person", describe_attributes(crop((220, 0, 0))))
    red_car = item("car", "car", describe_attributes(crop((0, 0, 220))))
    ranked = rank_by_attributes("red jacket", [blue_person, red_person, red_car])
    assert ranked[0]["track_id"] == "red"
    assert any("red" in reason for reason in ranked[0]["match_reasons"])
    assert ranked[0]["appearance"] == "attributes"

    ranked = rank_by_attributes("yellow cab", [blue_person, red_car])
    assert [r["track_id"] for r in ranked] == ["car"]


def test_rank_by_attributes_marks_unverified_accessories():
    person = item("p", "person", describe_attributes(crop((120, 120, 120))))
    ranked = rank_by_attributes("person with backpack", [person])
    assert ranked
    assert any("backpack unverified" in reason for reason in ranked[0]["match_reasons"])


def test_rank_items_blends_siglip_and_attributes():
    class FakeText:
        def embed_text(self, query):
            return np.array([1.0, 0.0], dtype="float32")

    red = item("red", "person", describe_attributes(crop((0, 0, 220))), embedding=[1.0, 0.0])
    blue = item("blue", "person", describe_attributes(crop((220, 0, 0))), embedding=[0.2, 0.98])
    ranked = rank_items("red person", [blue, red], text_embedder=FakeText(), k=2)
    assert ranked[0]["track_id"] == "red"
    assert ranked[0]["appearance"] == "siglip"
    assert ranked[0]["score"] > ranked[1]["score"]


def test_rank_items_without_text_embedder_uses_attributes():
    red = item("red", "person", describe_attributes(crop((0, 0, 220))))
    ranked = rank_items("red person", [red], text_embedder=None)
    assert ranked[0]["appearance"] == "attributes"


def test_rank_items_falls_back_when_text_embedder_raises():
    class Broken:
        def embed_text(self, query):
            raise RuntimeError("model unavailable")

    red = item("red", "person", describe_attributes(crop((0, 0, 220))))
    ranked = rank_items("red person", [red], text_embedder=Broken())
    assert ranked[0]["appearance"] == "attributes"


def test_cluster_filter():
    red = item("red", "person", describe_attributes(crop((0, 0, 220))), cluster="a")
    assert rank_by_attributes("red person", [red], cluster="b") == []
