"""Stdlib-only HTTP client for the Overlook service API.

The CLI deliberately depends on nothing beyond the standard library so that
``overlook --help``, catalog browsing and dry-run planning stay fast and work
in a bare venv.  A connection failure raises :class:`ApiUnavailable`; an HTTP
error response raises :class:`ApiError` with the service detail message.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class ApiUnavailable(Exception):
    """The service could not be reached at all (refused, timeout, DNS)."""


class ApiError(Exception):
    """The service answered with a non-2xx status."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _detail_from_body(raw: bytes) -> str:
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, UnicodeDecodeError):
        return raw.decode("utf-8", "replace")[:500] or "service error"
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, str):
        return detail
    if detail is not None:
        return json.dumps(detail)[:500]
    return json.dumps(payload)[:500]


class ApiClient:
    def __init__(self, base_url: str, timeout: float = 5.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def ping(self, timeout: float | None = None) -> bool:
        try:
            data = self.get("/api/health", timeout=min(timeout or self.timeout, 2.0))
        except Exception:  # noqa: BLE001 - any failure means "not up"
            return False
        return bool(data.get("ok", True)) if isinstance(data, dict) else False

    def get(self, path: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        return self._request("GET", path, params=params, timeout=timeout)

    def post(self, path: str, payload: dict[str, Any], timeout: float | None = None) -> Any:
        return self._request("POST", path, body=payload, timeout=timeout)

    def delete(self, path: str, timeout: float | None = None) -> Any:
        return self._request("DELETE", path, timeout=timeout)

    def get_bytes(
        self, path: str, params: dict[str, Any] | None = None, timeout: float | None = None
    ) -> tuple[bytes, str]:
        return self._request("GET", path, params=params, timeout=timeout, binary=True)

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        timeout: float | None = None,
        binary: bool = False,
    ) -> Any:
        url = self.base_url + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean, doseq=True)
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read()
                content_type = resp.headers.get("Content-Type", "application/octet-stream")
        except urllib.error.HTTPError as exc:
            raise ApiError(exc.code, _detail_from_body(exc.read())) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ApiUnavailable(f"{method} {url} failed: {exc}") from exc
        if binary:
            return raw, content_type
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))
