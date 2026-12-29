"""Run one claimed delivery job: Docs or an unsent Gmail draft. Never send."""

from __future__ import annotations

from typing import Any, Optional, Protocol

from worker.mcp_client import McpError
from worker.pulse_client import PulseError

DOC_URL = "https://docs.google.com/document/d/{doc_id}/edit"


class PulseApi(Protocol):
    def progress(self, **fields: Any) -> dict[str, Any]: ...
    def record_doc(self, doc_id: str, doc_url: str) -> dict[str, Any]: ...
    def record_doc_failed(self, reason: str) -> dict[str, Any]: ...
    def record_draft(self, draft_id: str) -> dict[str, Any]: ...
    def record_draft_failed(self, reason: str) -> dict[str, Any]: ...


class McpApi(Protocol):
    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


def _doc_url(doc_id: str, given: Optional[str] = None) -> str:
    if given and given.startswith("https://docs.google.com/document/d/"):
        return given
    return DOC_URL.format(doc_id=doc_id)


def _fail_doc(pulse: PulseApi, reason: str) -> None:
    try:
        pulse.record_doc_failed(reason)
    except PulseError:
        pass


def _fail_draft(pulse: PulseApi, reason: str) -> None:
    try:
        pulse.record_draft_failed(reason)
    except PulseError:
        pass


def run_claimed_job(snapshot: dict[str, Any], pulse: PulseApi, mcp: McpApi) -> None:
    job = snapshot.get("job") if isinstance(snapshot.get("job"), dict) else {}
    action = job.get("action")
    delivery = snapshot.get("delivery") if isinstance(snapshot.get("delivery"), dict) else {}
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    if action == "create_doc":
        _run_doc(snapshot, delivery, result, pulse, mcp)
        return
    if action == "create_draft":
        _run_draft(delivery, result, pulse, mcp)
        return
    raise PulseError("job:unknown_action")


def _run_doc(
    snapshot: dict[str, Any],
    delivery: dict[str, Any],
    result: dict[str, Any],
    pulse: PulseApi,
    mcp: McpApi,
) -> None:
    docs = delivery.get("docs") if isinstance(delivery.get("docs"), dict) else {}
    doc_id = str(result.get("doc_id") or "")
    doc_url = str(result.get("doc_url") or "")
    try:
        if not doc_id:
            tool = str(docs.get("tool") or "")
            arguments: dict[str, Any] = {
                "title": docs.get("title"),
                "body": docs.get("body"),
                "format": docs.get("format") or "markdown",
            }
            if tool == "replace_google_doc_body":
                arguments = {
                    "document": docs.get("document_id"),
                    "body": docs.get("body"),
                    "format": docs.get("format") or "markdown",
                }
            elif tool != "create_google_doc":
                raise McpError("mcp:unexpected_docs_tool")
            created = mcp.call_tool(tool, arguments)
            doc_id = str(created.get("document_id") or created.get("doc_id") or "")
            doc_url = _doc_url(doc_id, str(created.get("document_url") or created.get("doc_url") or ""))
            if not doc_id:
                raise McpError("mcp:missing_doc_id")
            pulse.progress(doc_id=doc_id, doc_url=doc_url)
        read_back = mcp.call_tool("get_google_doc", {"document": doc_id})
        body = str(read_back.get("body") or read_back.get("text") or "")
        expected = str(snapshot.get("pulse_txt") or "")
        warning = None
        if expected and body.replace("\r\n", "\n") != expected.replace("\r\n", "\n"):
            warning = "The Doc was created, but the read-back did not match the gated note. Open the Doc and check it."
            pulse.progress(doc_id=doc_id, doc_url=doc_url or _doc_url(doc_id), warning=warning)
        pulse.record_doc(doc_id, doc_url or _doc_url(doc_id))
    except (McpError, PulseError) as exc:
        reason = getattr(exc, "reason", str(exc))
        if doc_id:
            try:
                pulse.progress(doc_id=doc_id, doc_url=doc_url or _doc_url(doc_id))
            except PulseError:
                pass
            raise
        _fail_doc(pulse, str(reason))
        raise


def _run_draft(
    delivery: dict[str, Any],
    result: dict[str, Any],
    pulse: PulseApi,
    mcp: McpApi,
) -> None:
    gmail = delivery.get("gmail") if isinstance(delivery.get("gmail"), dict) else {}
    draft_id = str(result.get("draft_id") or "")
    try:
        if not draft_id:
            arguments: dict[str, Any] = {
                "to": gmail.get("to"),
                "subject": gmail.get("subject"),
                "body": gmail.get("body"),
            }
            if gmail.get("html_body"):
                arguments["html_body"] = gmail.get("html_body")
            created = mcp.call_tool("create_gmail_draft", arguments)
            draft_id = str(created.get("draft_id") or "")
            if not draft_id:
                raise McpError("mcp:missing_draft_id")
            pulse.progress(draft_id=draft_id)
        pulse.record_draft(draft_id)
    except (McpError, PulseError) as exc:
        reason = getattr(exc, "reason", str(exc))
        if draft_id:
            try:
                pulse.progress(draft_id=draft_id)
            except PulseError:
                pass
            raise
        _fail_draft(pulse, str(reason))
        raise
