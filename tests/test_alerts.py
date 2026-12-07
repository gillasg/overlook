import time

import pytest

from server.alerts import AlertEngine

NOW = 1_800_000_000.0


def _engine_for(rule_id):
    engine = AlertEngine()
    for rule in engine.rules:
        if rule["id"] != rule_id:
            engine.update_rule(rule["id"], {"enabled": False})
    return engine


def _tracks():
    return [
        {"id": "live:a:1", "camera_id": "cam-a", "class_name": "person", "duration": 12.0, "active": True, "confidence": 0.8},
        {"id": "live:a:2", "camera_id": "cam-a", "class_name": "person", "duration": 3.0, "active": True, "confidence": 0.7},
        {"id": "live:b:1", "camera_id": "cam-b", "class_name": "car", "duration": 2.0, "active": True, "confidence": 0.9},
    ]


def test_crowd_threshold_fires_and_respects_cooldown():
    engine = _engine_for("crowd-surge")
    engine.update_rule("crowd-surge", {"threshold": 2, "class_name": "person"})
    fired = engine.evaluate(_tracks(), now=NOW)
    assert [e["rule_id"] for e in fired] == ["crowd-surge"]
    assert fired[0]["count"] == 2
    assert fired[0]["source"] == "live"
    assert fired[0]["message"]

    again = engine.evaluate(_tracks(), now=NOW + 5)
    assert again == []
    after = engine.evaluate(_tracks(), now=NOW + 31)
    assert [e["rule_id"] for e in after] == ["crowd-surge"]


def test_camera_scoped_crowd_rule():
    engine = _engine_for("crowd-surge")
    engine.update_rule("crowd-surge", {"threshold": 2, "class_name": "person", "camera_id": "cam-b"})
    assert engine.evaluate(_tracks(), now=NOW) == []
    engine.update_rule("crowd-surge", {"threshold": 1, "class_name": "vehicle", "camera_id": "cam-b"})
    fired = engine.evaluate(_tracks(), now=NOW)
    assert fired and fired[0]["camera_id"] == "cam-b"


def test_dwell_rule_fires_on_long_track():
    engine = _engine_for("dwell-watch")
    engine.update_rule("dwell-watch", {"threshold": 10, "class_name": "person", "cooldown_s": 0})
    fired = engine.evaluate(_tracks(), now=NOW)
    assert [e["rule_id"] for e in fired] == ["dwell-watch"]
    assert fired[0]["duration"] == 12.0
    assert "dwell" in fired[0]["message"].lower()


def test_query_rule_matches_live_classes():
    engine = _engine_for("query-watch")
    engine.update_rule("query-watch", {"query": "yellow cab", "threshold": 1, "cooldown_s": 0})
    fired = engine.evaluate(_tracks(), now=NOW)
    assert [e["rule_id"] for e in fired] == ["query-watch"]
    assert fired[0]["query"] == "yellow cab"
    assert fired[0]["count"] == 1


def test_disabled_rule_never_fires():
    engine = _engine_for("crowd-surge")
    engine.update_rule("crowd-surge", {"enabled": False, "threshold": 1})
    assert engine.evaluate(_tracks(), now=NOW) == []


def test_rule_crud_and_test_event():
    engine = AlertEngine()
    rule = engine.add_rule({"name": "Bus watch", "type": "query_match", "query": "bus", "threshold": 2})
    assert rule["id"] == "bus-watch"
    assert engine.get_rule(rule["id"])["query"] == "bus"
    updated = engine.update_rule(rule["id"], {"enabled": False, "threshold": 4})
    assert updated["enabled"] is False and updated["threshold"] == 4
    event = engine.test_rule(rule["id"], now=NOW)
    assert event["test"] is True and event["rule_id"] == rule["id"]
    assert engine.delete_rule(rule["id"]) is True
    assert engine.get_rule(rule["id"]) is None


def test_rule_validation_rejects_unknown_type():
    engine = AlertEngine()
    with pytest.raises(ValueError):
        engine.add_rule({"name": "bad", "type": "not-a-rule"})


@pytest.fixture
def client():
    from server.alerts import alerts

    os_environ_live_off()
    from fastapi.testclient import TestClient

    from server.app import app

    alerts.reset()
    with TestClient(app) as c:
        yield c
    alerts.reset()


def os_environ_live_off():
    import os

    os.environ["OVERLOOK_LIVE"] = "0"


def test_alert_api_crud_and_ws(client):
    base = client.get("/api/alerts").json()
    assert {r["id"] for r in base["rules"]} >= {"crowd-surge", "dwell-watch", "query-watch"}

    created = client.post(
        "/api/alerts",
        json={"name": "Truck watch", "type": "query_match", "query": "truck", "threshold": 2},
    )
    assert created.status_code == 200
    rule_id = created.json()["id"]

    patched = client.patch(f"/api/alerts/{rule_id}", json={"enabled": False, "threshold": 5})
    assert patched.status_code == 200
    assert patched.json()["enabled"] is False and patched.json()["threshold"] == 5

    tested = client.post(f"/api/alerts/{rule_id}/test")
    assert tested.status_code == 200
    assert tested.json()["event"]["test"] is True

    evaluated = client.post("/api/alerts/evaluate")
    assert evaluated.status_code == 200
    assert "fired" in evaluated.json()

    assert client.delete(f"/api/alerts/{rule_id}").status_code == 200
    assert client.patch("/api/alerts/missing", json={"enabled": False}).status_code == 404

    with client.websocket_connect("/ws/alerts") as ws:
        payload = ws.receive_json()
        assert "rules" in payload and "events" in payload
        assert "new_event_ids" in payload


def test_alert_api_rejects_bad_payload(client):
    assert client.post("/api/alerts", json={"type": "nope"}).status_code == 422
    assert client.post("/api/alerts", json={"type": "crowd_threshold", "threshold": 0}).status_code == 422
