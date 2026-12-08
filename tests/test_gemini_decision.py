import json

import httpx
import pytest

from pipeline.gemini_decision import (
    GeminiDecisionClient,
    _parse_verdict,
    anomaly_prompt,
)


def test_disabled_client_makes_no_network_call():
    def explode(request):  # pragma: no cover - must never run
        raise AssertionError("network call while disabled")

    client = GeminiDecisionClient(enabled=False, api_key="key", transport=httpx.MockTransport(explode))
    result = client.triage("anything")
    assert result["ok"] is False
    assert result["enabled"] is False
    assert client.status()["reason"]


def test_enabled_client_parses_json_verdict():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-goog-api-key")
        body = json.loads(request.content)
        seen["prompt"] = body["contents"][0]["parts"][0]["text"]
        verdict = {"verdict": "notable", "reason": "count tripled", "confidence": 0.82}
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": json.dumps(verdict)}]}}]},
        )

    client = GeminiDecisionClient(
        enabled=True, api_key="secret", transport=httpx.MockTransport(handler)
    )
    result = client.triage("spike on cam-a")
    assert result["ok"] is True
    assert result["verdict"] == "notable"
    assert result["reason"] == "count tripled"
    assert result["confidence"] == 0.82
    assert "gemini-decision-1" in seen["url"]
    assert seen["key"] == "secret"
    assert "spike on cam-a" in seen["prompt"]


def test_http_error_returns_dict_not_exception():
    def handler(request):
        return httpx.Response(429, json={"error": "quota"})

    client = GeminiDecisionClient(enabled=True, api_key="k", transport=httpx.MockTransport(handler))
    result = client.triage("spike")
    assert result["ok"] is False
    assert result["enabled"] is True
    assert "429" in result["error"]


def test_parse_verdict_handles_fences_and_garbage():
    assert _parse_verdict('{"verdict":"routine"}')["verdict"] == "routine"
    assert _parse_verdict('prefix {"verdict":"notable","reason":"x"} suffix')["verdict"] == "notable"
    assert _parse_verdict("not json") == {}
    assert _parse_verdict("") == {}


def test_anomaly_prompt_is_grounded_in_numbers():
    prompt = anomaly_prompt(
        {
            "camera_id": "cam-a",
            "kind": "spike",
            "count": 12,
            "mean": 3.0,
            "std": 1.0,
            "z": 9.0,
            "samples": 24,
        },
        watchlist="crowd surge",
    )
    assert "cam-a" in prompt
    assert "12" in prompt and "3.0" in prompt and "9.0" in prompt
    assert "crowd surge" in prompt


@pytest.fixture
def client():
    import os

    os.environ["OVERLOOK_LIVE"] = "0"
    os.environ.pop("OVERLOOK_GEMINI_DECISION_ENABLED", None)
    os.environ.pop("GEMINI_API_KEY", None)
    from fastapi.testclient import TestClient

    from server.app import app

    with TestClient(app) as c:
        yield c


def test_triage_endpoint_is_skipped_when_disabled(client):
    res = client.post("/api/triage", json={"camera_id": "cam-a"})
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is False
    assert data["skipped"] is True
    assert data["enabled"] is False
