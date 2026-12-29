"""Delivery worker: MCP allowlist, job run, never send."""

from __future__ import annotations

import json
from typing import Any

import pytest

from worker.mcp_client import McpClient, McpError, extract_tool_payload, tool_is_forbidden
from worker.run_job import run_claimed_job


class FakeMcp:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((name, arguments))
        if name == "create_google_doc":
            return {
                "document_id": "doc-w44",
                "document_url": "https://docs.google.com/document/d/doc-w44/edit",
            }
        if name == "replace_google_doc_body":
            return {
                "document_id": arguments["document"],
                "document_url": f"https://docs.google.com/document/d/{arguments['document']}/edit",
            }
        if name == "get_google_doc":
            return {"document_id": arguments["document"], "body": "A short gated note for copy-off.\n"}
        if name == "create_gmail_draft":
            return {"draft_id": "draft-w44"}
        raise AssertionError(f"unexpected tool {name}")


class FakePulse:
    def __init__(self) -> None:
        self.progress_calls: list[dict[str, Any]] = []
        self.recorded_doc: tuple[str, str] | None = None
        self.recorded_draft: str | None = None
        self.failed: str | None = None

    def progress(self, **fields: Any) -> dict[str, Any]:
        self.progress_calls.append(fields)
        return {"ok": True}

    def record_doc(self, doc_id: str, doc_url: str) -> dict[str, Any]:
        self.recorded_doc = (doc_id, doc_url)
        return {"ok": True}

    def record_doc_failed(self, reason: str) -> dict[str, Any]:
        self.failed = reason
        return {"ok": True}

    def record_draft(self, draft_id: str) -> dict[str, Any]:
        self.recorded_draft = draft_id
        return {"ok": True}

    def record_draft_failed(self, reason: str) -> dict[str, Any]:
        self.failed = reason
        return {"ok": True}


def test_worker_refuses_send_tools() -> None:
    assert tool_is_forbidden("send_email") is True
    assert tool_is_forbidden("create_gmail_draft") is False
    client = McpClient("https://example.invalid/mcp", "secret", opener=lambda *args, **kwargs: None)
    with pytest.raises(McpError, match="forbidden_tool"):
        client.call_tool("send_email", {"to": ["a@example.com"]})


def test_extract_tool_payload_reads_json_text() -> None:
    payload = extract_tool_payload(
        {"content": [{"type": "text", "text": json.dumps({"draft_id": "abc"})}]}
    )
    assert payload["draft_id"] == "abc"


def test_extract_tool_payload_unwraps_fastmcp_result_string() -> None:
    inner = {
        "status": "created",
        "document_id": "doc-w44",
        "document_url": "https://docs.google.com/document/d/doc-w44/edit",
        "title": "Groww weekly pulse — 2026-W44",
    }
    payload = extract_tool_payload(
        {
            "content": [{"type": "text", "text": json.dumps(inner)}],
            "structuredContent": {"result": json.dumps(inner)},
            "isError": False,
        }
    )
    assert payload["document_id"] == "doc-w44"
    assert payload["document_url"].endswith("/doc-w44/edit")


def test_create_doc_job_records_ids_and_never_sends() -> None:
    mcp = FakeMcp()
    pulse = FakePulse()
    run_claimed_job(
        {
            "job": {"action": "create_doc", "result": {}},
            "delivery": {
                "step": "docs",
                "docs": {
                    "tool": "create_google_doc",
                    "title": "Groww weekly pulse — 2026-W44",
                    "body": "# Note\n",
                    "format": "markdown",
                },
            },
            "pulse_txt": "A short gated note for copy-off.\n",
        },
        pulse,
        mcp,
    )
    assert [name for name, _ in mcp.calls] == ["create_google_doc", "get_google_doc"]
    assert pulse.recorded_doc == ("doc-w44", "https://docs.google.com/document/d/doc-w44/edit")
    assert "send_email" not in [name for name, _ in mcp.calls]


def test_create_doc_job_resumes_from_a_saved_doc_id() -> None:
    mcp = FakeMcp()
    pulse = FakePulse()
    run_claimed_job(
        {
            "job": {
                "action": "create_doc",
                "result": {
                    "doc_id": "doc-w44",
                    "doc_url": "https://docs.google.com/document/d/doc-w44/edit",
                },
            },
            "delivery": {"step": "docs", "docs": {"tool": "create_google_doc", "body": "# Note\n"}},
            "pulse_txt": "A short gated note for copy-off.\n",
        },
        pulse,
        mcp,
    )
    assert [name for name, _ in mcp.calls] == ["get_google_doc"]
    assert pulse.recorded_doc[0] == "doc-w44"


def test_create_draft_job_uses_delivery_payload() -> None:
    mcp = FakeMcp()
    pulse = FakePulse()
    run_claimed_job(
        {
            "job": {"action": "create_draft", "result": {}},
            "delivery": {
                "step": "gmail",
                "gmail": {
                    "to": ["pulse-ops@groww-team.in"],
                    "subject": "Groww weekly pulse — 2026-W44",
                    "body": "note\n",
                    "html_body": "<p>note</p>",
                },
            },
        },
        pulse,
        mcp,
    )
    assert mcp.calls[0][0] == "create_gmail_draft"
    assert mcp.calls[0][1]["html_body"] == "<p>note</p>"
    assert pulse.recorded_draft == "draft-w44"
