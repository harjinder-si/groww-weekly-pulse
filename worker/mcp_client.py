"""Call the Google Workspace MCP over HTTPS. Never send mail.

This client lives in the worker, not in pulse src/. It talks MCP JSON-RPC.
It does not use a Google REST or OAuth client.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any, Callable, Optional

ALLOWED_TOOLS = frozenset(
    {
        "create_google_doc",
        "replace_google_doc_body",
        "get_google_doc",
        "create_gmail_draft",
    }
)
_FORBIDDEN_PATTERN = re.compile(r"(?:^|[^a-z])(?:send|schedule|forward)(?:[^a-z]|$)")
_PROTOCOL_VERSION = "2024-11-05"


class McpError(RuntimeError):
    """Connector missing, refused, or returned an unusable result."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def tool_is_forbidden(name: str) -> bool:
    lowered = (name or "").strip().lower()
    if lowered in ALLOWED_TOOLS:
        return False
    return bool(_FORBIDDEN_PATTERN.search(lowered)) or lowered not in ALLOWED_TOOLS


def _parse_sse_or_json(raw: bytes, content_type: str) -> dict[str, Any]:
    text = raw.decode("utf-8")
    if "text/event-stream" in (content_type or "") or text.lstrip().startswith("event:"):
        data_lines = []
        for line in text.splitlines():
            if line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if not data_lines:
            raise McpError("mcp:empty_sse")
        text = "\n".join(data_lines)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise McpError("mcp:invalid_json") from exc
    if not isinstance(payload, dict):
        raise McpError("mcp:invalid_json")
    return payload


_PAYLOAD_KEYS = ("document_id", "document_url", "draft_id", "body", "title", "doc_id", "status")


def _as_dict(value: Any) -> Optional[dict[str, Any]]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, dict):
            return parsed
    return None


def _unwrap_tool_payload(value: Any) -> Optional[dict[str, Any]]:
    payload = _as_dict(value)
    if payload is None:
        return None
    wrapped = payload.get("result")
    inner = _as_dict(wrapped)
    if inner is not None and any(key in inner for key in _PAYLOAD_KEYS):
        return inner
    if any(key in payload for key in _PAYLOAD_KEYS):
        return payload
    return payload


def extract_tool_payload(result: Any) -> dict[str, Any]:
    if not isinstance(result, dict):
        raise McpError("mcp:empty_tool_result")
    if result.get("isError"):
        raise McpError("mcp:tool_error")
    structured = _unwrap_tool_payload(result.get("structuredContent"))
    if structured is not None and any(key in structured for key in _PAYLOAD_KEYS):
        return structured
    for item in result.get("content") or []:
        if not isinstance(item, dict) or item.get("type") != "text":
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        parsed = _unwrap_tool_payload(text)
        if parsed is not None:
            return parsed
        return {"text": text}
    if structured is not None:
        return structured
    if any(key in result for key in _PAYLOAD_KEYS):
        return result
    raise McpError("mcp:empty_tool_result")


class McpClient:
    def __init__(
        self,
        url: str,
        bearer: str,
        *,
        opener: Optional[Callable[..., Any]] = None,
        timeout: int = 60,
    ) -> None:
        if not url.strip():
            raise McpError("mcp:url_missing")
        if not bearer.strip():
            raise McpError("mcp:bearer_missing")
        self.url = url.strip()
        self._bearer = bearer.strip()
        self._opener = opener or urllib.request.urlopen
        self._timeout = timeout
        self._session_id: Optional[str] = None
        self._next_id = 1
        self._ready = False

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self._bearer}",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _post(self, payload: dict[str, Any], *, expect_body: bool = True) -> Optional[dict[str, Any]]:
        request = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                session = response.headers.get("Mcp-Session-Id") or response.headers.get("mcp-session-id")
                if session:
                    self._session_id = session
                raw = response.read()
                content_type = response.headers.get("Content-Type") or ""
                status = getattr(response, "status", 200)
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise McpError("mcp:unauthorized") from exc
            raise McpError(f"mcp:http_{exc.code}") from exc
        except urllib.error.URLError as exc:
            raise McpError("mcp:unreachable") from exc
        if status == 401:
            raise McpError("mcp:unauthorized")
        if not expect_body:
            return None
        if not raw:
            raise McpError("mcp:empty_response")
        message = _parse_sse_or_json(raw, content_type)
        if message.get("error"):
            raise McpError("mcp:rpc_error")
        return message

    def connect(self) -> None:
        if self._ready:
            return
        init_id = self._next_id
        self._next_id += 1
        self._post(
            {
                "jsonrpc": "2.0",
                "id": init_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": _PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "groww-pulse-delivery-worker", "version": "0.1"},
                },
            }
        )
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_body=False)
        listed = self._post(
            {
                "jsonrpc": "2.0",
                "id": self._next_id,
                "method": "tools/list",
                "params": {},
            }
        )
        self._next_id += 1
        tools = ((listed or {}).get("result") or {}).get("tools") or []
        names = {str(item.get("name") or "") for item in tools if isinstance(item, dict)}
        missing = sorted(ALLOWED_TOOLS - names)
        if missing:
            raise McpError("mcp:tools_missing")
        self._ready = True

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if tool_is_forbidden(name) or name not in ALLOWED_TOOLS:
            raise McpError(f"mcp:forbidden_tool:{name}")
        self.connect()
        call_id = self._next_id
        self._next_id += 1
        message = self._post(
            {
                "jsonrpc": "2.0",
                "id": call_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        return extract_tool_payload((message or {}).get("result"))
