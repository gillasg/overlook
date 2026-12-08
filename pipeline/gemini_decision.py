"""Optional natural-language triage for anomaly events.

This client is isolated on purpose:

* it is disabled unless ``OVERLOOK_GEMINI_DECISION_ENABLED=1`` **and** ``GEMINI_API_KEY``
  is present;
* it never runs during pytest because nothing calls it unless a test injects a mock
  transport;
* any network or parse failure returns a normal ``{ok: false, error}`` dictionary instead
  of raising, so the API and the radar keep working without a key.

A triage response is advisory. The deterministic z-score remains the source of truth and
is shown next to every verdict.
"""

from __future__ import annotations

import json
import os

import httpx

from envutil import env

DEFAULT_MODEL = "gemini-decision-1"
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

SYSTEM_CONTEXT = (
    "You triage live public-camera anomaly events for a spatial radar. "
    "Only use the numbers and labels provided. Never invent detections, identities or "
    "locations. Answer with strict JSON: "
    '{"verdict":"notable|routine|uncertain","reason":"one short sentence","confidence":0.0}'
)


def _as_bool(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


class GeminiDecisionClient:
    def __init__(
        self,
        *,
        enabled: bool | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 12.0,
        transport: httpx.BaseTransport | None = None,
    ):
        self.model = model or env("GEMINI_DECISION_MODEL", DEFAULT_MODEL) or DEFAULT_MODEL
        self.api_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
        if enabled is None:
            enabled = _as_bool(env("GEMINI_DECISION_ENABLED", "0"))
        self.enabled = bool(enabled and self.api_key)
        self.timeout = timeout
        self._transport = transport

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "configured": bool(self.api_key),
            "model": self.model,
            "reason": None
            if self.enabled
            else ("GEMINI_API_KEY missing" if not self.api_key else "OVERLOOK_GEMINI_DECISION_ENABLED=0"),
        }

    def _client(self) -> httpx.Client:
        kwargs: dict = {"timeout": self.timeout}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    def triage(self, prompt: str, context: dict | None = None) -> dict:
        if not self.enabled:
            return {"ok": False, "enabled": False, "error": "triage disabled", **self.status()}
        text = SYSTEM_CONTEXT + "\n\n" + prompt
        if context:
            text += "\n\ncontext: " + json.dumps(context, separators=(",", ":"), default=str)
        payload = {
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {
                "temperature": 0.1,
                "maxOutputTokens": 200,
                "responseMimeType": "application/json",
            },
        }
        url = ENDPOINT.format(model=self.model)
        try:
            with self._client() as client:
                response = client.post(
                    url,
                    json=payload,
                    headers={"x-goog-api-key": self.api_key, "content-type": "application/json"},
                )
            response.raise_for_status()
            data = response.json()
            raw_text = (
                data.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            )
            verdict = _parse_verdict(raw_text)
            return {
                "ok": True,
                "enabled": True,
                "model": self.model,
                "verdict": verdict.get("verdict", "uncertain"),
                "reason": verdict.get("reason", ""),
                "confidence": verdict.get("confidence"),
                "raw": raw_text[:400],
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "enabled": True, "model": self.model, "error": str(exc)[:300]}


def _parse_verdict(raw: str) -> dict:
    raw = (raw or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(raw[start : end + 1])
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                return {}
    return {}


def anomaly_prompt(anomaly: dict, watchlist: str | None = None) -> str:
    lines = [
        "Live anomaly event:",
        f"- camera: {anomaly.get('camera_id')}",
        f"- kind: {anomaly.get('kind')}",
        f"- current count: {anomaly.get('count')}",
        f"- rolling mean: {anomaly.get('mean')} (std {anomaly.get('std')})",
        f"- z-score: {anomaly.get('z')} over {anomaly.get('samples')} live samples",
    ]
    if watchlist:
        lines.append(f"Operator watchlist: {watchlist}")
    lines.append("Decide whether this is notable or routine.")
    return "\n".join(lines)
