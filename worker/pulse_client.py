"""Talk to the pulse desk over HTTPS. The worker holds the operator token."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable, Optional


class PulseError(RuntimeError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class PulseClient:
    def __init__(
        self,
        base_url: str,
        operator_token: str = "",
        *,
        opener: Optional[Callable[..., Any]] = None,
        timeout: int = 30,
    ) -> None:
        if not base_url.strip():
            raise PulseError("pulse:url_missing")
        self.base_url = base_url.rstrip("/")
        self._token = operator_token.strip()
        self._opener = opener or urllib.request.urlopen
        self._timeout = timeout

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def request(self, method: str, path: str, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        data = None if body is None and method == "GET" else json.dumps(body or {}).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=self._headers(),
            method=method,
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                raw = response.read()
                status = getattr(response, "status", 200)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                payload = json.loads(exc.read().decode("utf-8"))
                detail = str(payload.get("error") or "")
            except Exception:
                detail = ""
            if exc.code == 401:
                raise PulseError("pulse:unauthorized") from exc
            raise PulseError(detail or f"pulse:http_{exc.code}") from exc
        except urllib.error.URLError as exc:
            raise PulseError("pulse:unreachable") from exc
        if status == 401:
            raise PulseError("pulse:unauthorized")
        if not raw:
            return {}
        try:
            payload = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as exc:
            raise PulseError("pulse:invalid_json") from exc
        if not isinstance(payload, dict):
            raise PulseError("pulse:invalid_json")
        return payload

    def snapshot(self) -> dict[str, Any]:
        return self.request("GET", "/api/delivery/job")

    def claim(self) -> dict[str, Any]:
        return self.request("POST", "/api/delivery/job/claim", {})

    def progress(self, **fields: Any) -> dict[str, Any]:
        return self.request("POST", "/api/delivery/job/progress", fields)

    def record_doc(self, doc_id: str, doc_url: str) -> dict[str, Any]:
        return self.request("POST", "/api/delivery/record-doc", {"doc_id": doc_id, "doc_url": doc_url})

    def record_doc_failed(self, reason: str) -> dict[str, Any]:
        return self.request("POST", "/api/delivery/record-doc-failed", {"reason": reason})

    def record_draft(self, draft_id: str) -> dict[str, Any]:
        return self.request("POST", "/api/delivery/record-draft", {"draft_id": draft_id})

    def record_draft_failed(self, reason: str) -> dict[str, Any]:
        return self.request("POST", "/api/delivery/record-draft-failed", {"reason": reason})
