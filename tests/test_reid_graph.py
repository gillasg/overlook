from pipeline.reid_graph import (
    TravelTimeGraph,
    build_edges,
    build_trajectories,
    class_group,
    link_live_tracks,
    node_from_track,
)

METRES_PER_DEG_LAT = 111_320.0


def lat_offset(metres: float) -> float:
    return metres / METRES_PER_DEG_LAT


def track(
    track_id,
    camera_id,
    *,
    lat=35.0,
    lon=139.0,
    started_at=1000.0,
    duration=5.0,
    class_name="person",
    embedding=(1.0, 0.0, 0.0),
    cluster="test",
):
    return {
        "id": track_id,
        "camera_id": camera_id,
        "cluster": cluster,
        "class_name": class_name,
        "started_at": started_at,
        "duration": duration,
        "lat": lat,
        "lon": lon,
        "last_lat": lat,
        "last_lon": lon,
        "confidence": 0.9,
        "crop": f"crops/{track_id}.jpg",
        "_embedding": list(embedding),
    }


def test_class_group():
    assert class_group("person") == "person"
    assert class_group("car") == "vehicle"
    assert class_group("traffic_light") is None


def test_node_from_track_uses_exit_position():
    node = node_from_track({**track("a", "cam-a"), "last_lat": 35.001, "last_lon": 139.002})
    assert node.exit_lat == 35.001
    assert node.exit_lon == 139.002
    assert node.enter_at == 1000.0 and node.exit_at == 1005.0


def test_travel_time_graph_links_plausible_person_handoff():
    a = track("a", "cam-a")
    b = track("b", "cam-b", lat=35.0 + lat_offset(50), started_at=1025)
    edges = build_edges([node_from_track(a), node_from_track(b)])
    assert len(edges) == 1
    edge = edges[0]
    assert abs(edge["distance_m"] - 50.0) < 0.5
    assert edge["gap_s"] == 20.0
    assert edge["speed_mps"] == 2.5
    assert edge["appearance_score"] == 1.0


def test_graph_rejects_distance_speed_and_appearance_outliers():
    base = track("a", "cam-a")
    too_far = track("b", "cam-b", lat=35.0 + lat_offset(700), started_at=1025)
    too_fast = track("c", "cam-c", lat=35.0 + lat_offset(400), started_at=1100)
    wrong_look = track("d", "cam-d", lat=35.0 + lat_offset(40), embedding=(0.0, 1.0, 0.0))
    other_class = track("e", "cam-e", lat=35.0 + lat_offset(40), class_name="car")
    same_camera = track("f", "cam-a", lat=35.0 + lat_offset(40))

    assert build_edges([node_from_track(base), node_from_track(too_far)]) == []
    assert build_edges([node_from_track(base), node_from_track(too_fast)]) == []
    assert build_edges([node_from_track(base), node_from_track(wrong_look)]) == []
    assert build_edges([node_from_track(base), node_from_track(other_class)]) == []
    assert build_edges([node_from_track(base), node_from_track(same_camera)]) == []


def test_vehicle_gate_covers_freeway_speed_and_distance():
    a = track("a", "cam-a", class_name="car")
    b = track(
        "b",
        "cam-b",
        class_name="car",
        lat=35.0 + lat_offset(1000),
        started_at=1060,
    )
    edges = build_edges([node_from_track(a), node_from_track(b)])
    assert len(edges) == 1
    assert edges[0]["speed_mps"] > 10


def test_multi_hop_trajectory_and_handoff_timeline():
    a = track("a", "cam-a")
    b = track("b", "cam-b", lat=35.0 + lat_offset(50), started_at=1025)
    c = track("c", "cam-c", lat=35.0 + lat_offset(90), started_at=1055)
    trajectories = build_trajectories([a, b, c], camera_names={"cam-a": "A", "cam-b": "B", "cam-c": "C"})
    assert len(trajectories) == 1
    trajectory = trajectories[0]
    assert trajectory["entity_id"] == "T001"
    assert trajectory["track_ids"] == ["a", "b", "c"]
    assert trajectory["cameras"] == ["cam-a", "cam-b", "cam-c"]
    assert len(trajectory["handoffs"]) == 2
    assert trajectory["handoffs"][0]["from_camera_name"] == "A"
    assert trajectory["nodes"][1]["camera_name"] == "B"
    assert len(trajectory["coordinates"]) >= 3
    assert trajectory["distance_m"] > 0
    assert trajectory["source"] == "archive"
    assert trajectory["label"] == "ARCHIVE"
    assert trajectory["match"] == "appearance+travel-time"


def test_trajectory_api_reports_appearance_unavailable_honestly():
    a = track("a", "cam-a", embedding=())
    b = track("b", "cam-b", lat=35.0 + lat_offset(50), started_at=1025, embedding=())
    trajectories = build_trajectories([a, b])
    assert len(trajectories) == 1
    trajectory = trajectories[0]
    assert trajectory["appearance"] == "unavailable"
    assert trajectory["match"] == "travel-time"
    assert trajectory["handoffs"][0]["appearance_score"] is None


def test_cluster_filter_and_singletons():
    a = track("a", "cam-a")
    b = track("b", "cam-b", lat=35.0 + lat_offset(50), started_at=1025, cluster="other")
    assert build_trajectories([a, b], cluster="test") == []
    assert build_trajectories([a], min_nodes=2) == []


def test_live_links_are_proximity_only_and_badged_live():
    a = track("a", "live-a", started_at=2000)
    b = track("b", "live-b", lat=35.0 + lat_offset(60), started_at=2003)
    trajectories = link_live_tracks(
        [{**a, "source": "live"}, {**b, "source": "live"}],
        camera_names={"live-a": "Live A", "live-b": "Live B"},
    )
    assert len(trajectories) == 1
    trajectory = trajectories[0]
    assert trajectory["source"] == "live"
    assert trajectory["label"] == "LIVE"
    assert trajectory["appearance"] == "unavailable"
    assert trajectory["match"] == "travel-time"
    assert trajectory["handoffs"][0]["appearance_score"] is None
    assert trajectory["nodes"][0]["camera_name"] == "Live A"


def test_travel_time_graph_facade():
    a = track("a", "cam-a")
    b = track("b", "cam-b", lat=35.0 + lat_offset(50), started_at=1025)
    graph = TravelTimeGraph([a, b], camera_names={"cam-a": "A", "cam-b": "B"})
    assert len(graph.edges) == 1
    assert graph.trajectories()[0]["track_ids"] == ["a", "b"]
