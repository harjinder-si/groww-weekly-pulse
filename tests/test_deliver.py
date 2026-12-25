"""Phase 7: deliver bookkeeping (gate refusal, payloads, resume, RunRecord) with MCP mocked."""

from __future__ import annotations

import ast
import json
from datetime import date
from pathlib import Path
from typing import Any, Optional

import pytest
import yaml

from src import deliver
from src.config import validate_raw_config
from src.deliver import DeliverError
from src.note_markdown import html_visible_text, plain_text
from src.run import run_pipeline

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
EXPORT = FIXTURES / "synthetic_groww_reviews.fixture.csv"
RUN_DATE = date(2026, 12, 17)
RECIPIENT = "ops@example.com"


def _config(**overrides: Any):
    raw = yaml.safe_load((ROOT / "config" / "pipeline.yaml").read_text(encoding="utf-8"))
    raw["export_path"] = str(EXPORT)
    raw["allow_short_export"] = True
    raw["recipient"] = RECIPIENT
    raw.update(overrides)
    return validate_raw_config(raw, project_root=ROOT)


def _local_pass(root: Path, cfg=None) -> str:
    cfg = cfg or _config()
    result = run_pipeline(
        config=cfg,
        mode="local",
        project_root=root,
        export_file=EXPORT,
        run_date=RUN_DATE,
        use_llm=False,
    )
    assert result.gate.passed, result.gate.failed_rules
    assert result.week is not None
    return result.week


def _note(root: Path) -> str:
    return (root / "data" / "out" / "pulse.txt").read_text(encoding="utf-8")


def _markdown(root: Path) -> str:
    return (root / "data" / "out" / "pulse.md").read_text(encoding="utf-8")


def _record(root: Path, week: str) -> dict[str, Any]:
    return json.loads((root / "data" / "runs" / f"{week}.json").read_text(encoding="utf-8"))


class FakeMcp:
    """Stands in for the Docs/Gmail MCP tools the agent calls.

    docs[id]["body"] is what get_google_doc reads back (Markdown markers removed);
    docs[id]["written"] is the body passed in.
    """

    def __init__(self, *, fail_docs: bool = False, fail_gmail: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.docs: dict[str, dict[str, str]] = {}
        self.drafts: dict[str, dict[str, Any]] = {}
        self.fail_docs = fail_docs
        self.fail_gmail = fail_gmail

    @staticmethod
    def _stored(args: dict[str, Any]) -> dict[str, str]:
        body = args["body"]
        if args.get("format", "plain") == "markdown":
            return {"body": plain_text(body), "written": body}
        return {"body": body, "written": body}

    def call(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((tool, args))
        if tool in deliver.FORBIDDEN_TOOLS:
            raise AssertionError(f"forbidden tool called: {tool}")
        if tool == "create_google_doc":
            if self.fail_docs:
                raise RuntimeError("upstream_error")
            doc_id = f"doc{len(self.docs) + 1:012d}"
            self.docs[doc_id] = {"title": args["title"], **self._stored(args)}
            return {"document_id": doc_id, "document_url": f"https://docs.google.com/document/d/{doc_id}/edit"}
        if tool == "replace_google_doc_body":
            if self.fail_docs:
                raise RuntimeError("upstream_error")
            self.docs[args["document"]].update(self._stored(args))
            doc_id = args["document"]
            return {"document_id": doc_id, "document_url": f"https://docs.google.com/document/d/{doc_id}/edit"}
        if tool == "create_gmail_draft":
            if self.fail_gmail:
                raise RuntimeError("upstream_error")
            draft_id = f"r-{len(self.drafts) + 1}"
            self.drafts[draft_id] = dict(args)
            return {"draft_id": draft_id}
        raise AssertionError(f"unexpected tool {tool}")

    def tools(self) -> list[str]:
        return [name for name, _ in self.calls]


def _agent_deliver(root: Path, mcp: FakeMcp, cfg=None, *, short_body: bool = False) -> None:
    """The agent's loop: prepare → Docs → record-doc → Gmail → record-draft."""
    cfg = cfg or _config()
    payload, _ = deliver.prepare(root=root, config=cfg, short_body=short_body)
    if payload.step == "docs":
        docs = payload.docs
        assert docs is not None
        try:
            if docs["action"] == "create":
                result = mcp.call(
                    "create_google_doc",
                    {"title": docs["title"], "body": docs["body"], "format": docs["format"]},
                )
            else:
                result = mcp.call(
                    "replace_google_doc_body",
                    {"document": docs["document_id"], "body": docs["body"], "format": docs["format"]},
                )
        except RuntimeError as exc:
            deliver.record_doc_failed(reason=str(exc), root=root)
            return
        payload, _ = deliver.record_doc(
            doc_id=result["document_id"],
            doc_url=result["document_url"],
            root=root,
            config=cfg,
            short_body=short_body,
        )
    gmail = payload.gmail
    assert gmail is not None
    args = {key: gmail[key] for key in ("to", "subject", "body", "html_body") if key in gmail}
    try:
        result = mcp.call("create_gmail_draft", args)
    except RuntimeError as exc:
        deliver.record_draft_failed(reason=str(exc), root=root)
        return
    deliver.record_draft(draft_id=result["draft_id"], root=root)


# --- Gate refusal (EC-DEL-11) ---


def test_refuses_without_artifacts(tmp_path: Path) -> None:
    with pytest.raises(DeliverError, match="gate_not_passed:artifacts_missing"):
        deliver.prepare(root=tmp_path, config=_config())


def test_refuses_when_gate_failed(tmp_path: Path) -> None:
    week = _local_pass(tmp_path)
    path = tmp_path / "data" / "runs" / f"{week}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["gate_result"] = "fail"
    path.write_text(json.dumps(data), encoding="utf-8")
    mcp = FakeMcp()
    with pytest.raises(DeliverError, match="gate_not_passed:gate_result_fail"):
        _agent_deliver(tmp_path, mcp)
    assert mcp.calls == []


def test_refuses_when_pulse_txt_edited_after_gate(tmp_path: Path) -> None:
    _local_pass(tmp_path)
    txt = tmp_path / "data" / "out" / "pulse.txt"
    txt.write_text(txt.read_text(encoding="utf-8") + "extra line\n", encoding="utf-8")
    with pytest.raises(DeliverError, match="pulse_txt_changed_since_gate"):
        deliver.prepare(root=tmp_path, config=_config())


def test_refuses_when_pulse_md_edited_after_gate(tmp_path: Path) -> None:
    _local_pass(tmp_path)
    md = tmp_path / "data" / "out" / "pulse.md"
    md.write_text(md.read_text(encoding="utf-8").replace("## Summary", "## **Summary**"), encoding="utf-8")
    with pytest.raises(DeliverError, match="pulse_md_changed_since_gate"):
        deliver.prepare(root=tmp_path, config=_config())


def test_refuses_record_without_fingerprint(tmp_path: Path) -> None:
    week = _local_pass(tmp_path)
    path = tmp_path / "data" / "runs" / f"{week}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["note_sha256"] = None
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(DeliverError, match="no_note_fingerprint"):
        deliver.prepare(root=tmp_path, config=_config())


def test_cli_refusal_points_at_local_mode(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(deliver, "_project_root", lambda: tmp_path)
    assert deliver.main(["prepare"]) == 1
    err = capsys.readouterr().err
    assert "gate_not_passed" in err
    assert "--mode local" in err


# --- Happy path (EC-DEL-03, EC-DEL-05, EC-DEL-07) ---


def test_first_deliver_creates_doc_then_draft(tmp_path: Path) -> None:
    week = _local_pass(tmp_path)
    note = _note(tmp_path)
    mcp = FakeMcp()
    _agent_deliver(tmp_path, mcp)

    assert mcp.tools() == ["create_google_doc", "create_gmail_draft"]
    (doc_id, doc), = mcp.docs.items()
    assert doc["title"] == f"Groww weekly pulse — {week}"
    assert mcp.calls[0][1]["format"] == "markdown"
    assert doc["written"] == _markdown(tmp_path)
    assert doc["body"] == note

    (draft_id, draft), = mcp.drafts.items()
    doc_url = f"https://docs.google.com/document/d/{doc_id}/edit"
    assert draft["to"] == [RECIPIENT]
    assert draft["subject"] == f"Groww weekly pulse — {week}"
    assert draft["body"] == note.rstrip() + "\n\n" + doc_url + "\n"
    assert draft["body"].splitlines()[-1] == doc_url
    html_body = draft["html_body"]
    assert "<h1" in html_body and "<strong>" in html_body and "<ol" in html_body
    assert f'href="{doc_url}"' in html_body
    visible = " ".join(html_visible_text(html_body).split())
    for line in note.splitlines():
        assert " ".join(line.split()) in visible

    record = _record(tmp_path, week)
    assert record["mode"] == "deliver"
    assert record["gate_result"] == "pass"
    assert record["last_step"] == "complete"
    assert record["doc_id"] == doc_id
    assert record["doc_url"] == doc_url
    assert record["draft_id"] == draft_id
    assert record["window_start"] and record["window_end"]
    assert record["review_count"] > 0 and record["theme_counts"]
    assert record["started_at"] and record["finished_at"]
    assert record["failed_rules"] == []
    assert not (tmp_path / "data" / "out" / "delivery.json").exists()


def test_doc_and_draft_carry_no_source_id(tmp_path: Path) -> None:
    _local_pass(tmp_path)
    pulse = json.loads((tmp_path / "data" / "out" / "pulse.json").read_text(encoding="utf-8"))
    source_ids = [q["source_id"] for q in pulse["quotes"]]
    assert source_ids
    mcp = FakeMcp()
    _agent_deliver(tmp_path, mcp)
    for _, args in mcp.calls:
        for text in (args["body"], args.get("html_body") or ""):
            assert "source_id" not in text
            assert not any(sid in text for sid in source_ids)


def test_ids_saved_before_drafting(tmp_path: Path) -> None:
    week = _local_pass(tmp_path)
    cfg = _config()
    deliver.prepare(root=tmp_path, config=cfg)
    deliver.record_doc(
        doc_id="abc123def456",
        doc_url="https://docs.google.com/document/d/abc123def456/edit",
        root=tmp_path,
        config=cfg,
    )
    record = _record(tmp_path, week)
    assert record["doc_id"] == "abc123def456"
    assert record["last_step"] == "docs_done"
    assert record["draft_id"] is None
    payload = json.loads((tmp_path / "data" / "out" / "delivery.json").read_text(encoding="utf-8"))
    assert payload["step"] == "gmail"
    assert payload["gmail"]["tool"] == "create_gmail_draft"
    assert "send" not in payload["gmail"]


def test_short_body_is_pointer_plus_url(tmp_path: Path) -> None:
    week = _local_pass(tmp_path)
    mcp = FakeMcp()
    _agent_deliver(tmp_path, mcp, short_body=True)
    (doc_id, doc), = mcp.docs.items()
    assert doc["body"] == _note(tmp_path)
    (_, draft), = mcp.drafts.items()
    assert "html_body" not in draft
    lines = draft["body"].strip().splitlines()
    assert len(lines) == 2
    assert week in lines[0]
    assert lines[1] == f"https://docs.google.com/document/d/{doc_id}/edit"


# --- Docs failure (EC-DEL-02) ---


def test_docs_failure_creates_no_draft_and_no_url(tmp_path: Path) -> None:
    week = _local_pass(tmp_path)
    mcp = FakeMcp(fail_docs=True)
    _agent_deliver(tmp_path, mcp)
    assert mcp.tools() == ["create_google_doc"]
    record = _record(tmp_path, week)
    assert record["last_step"] == "docs_failed"
    assert record["doc_id"] is None and record["doc_url"] is None
    assert record["draft_id"] is None
    assert record["failed_rules"][0].startswith("docs_failed:")


def test_record_draft_refused_without_doc(tmp_path: Path) -> None:
    _local_pass(tmp_path)
    deliver.prepare(root=tmp_path, config=_config())
    with pytest.raises(DeliverError, match="docs_not_done"):
        deliver.record_draft(draft_id="r-1", root=tmp_path)


@pytest.mark.parametrize(
    "doc_url",
    [
        "https://docs.google.com/document/d/otherid12345/edit",
        "https://example.com/document/d/abc123def456/edit",
        "",
    ],
)
def test_record_doc_rejects_url_not_from_docs(tmp_path: Path, doc_url: str) -> None:
    week = _local_pass(tmp_path)
    deliver.prepare(root=tmp_path, config=_config())
    with pytest.raises(DeliverError, match="url_does_not_match_doc_id"):
        deliver.record_doc(doc_id="abc123def456", doc_url=doc_url, root=tmp_path, config=_config())
    assert _record(tmp_path, week)["doc_url"] is None


# --- Gmail failure + draft-only resume (EC-DEL-13) ---


def test_gmail_failure_keeps_doc_then_draft_only_resume(tmp_path: Path) -> None:
    week = _local_pass(tmp_path)
    failing = FakeMcp(fail_gmail=True)
    _agent_deliver(tmp_path, failing)
    record = _record(tmp_path, week)
    assert record["last_step"] == "gmail_failed"
    doc_id = record["doc_id"]
    assert doc_id and record["doc_url"]
    assert record["draft_id"] is None

    resume = FakeMcp()
    resume.docs = dict(failing.docs)
    _agent_deliver(tmp_path, resume)
    assert resume.tools() == ["create_gmail_draft"]
    record = _record(tmp_path, week)
    assert record["doc_id"] == doc_id
    assert record["draft_id"]
    assert record["last_step"] == "complete"


# --- Same-week rerun (EC-DEL-04) ---


def test_same_week_rerun_updates_doc_and_creates_new_draft(tmp_path: Path) -> None:
    week = _local_pass(tmp_path)
    mcp = FakeMcp()
    _agent_deliver(tmp_path, mcp)
    first = _record(tmp_path, week)

    _agent_deliver(tmp_path, mcp)
    second = _record(tmp_path, week)

    assert mcp.tools() == [
        "create_google_doc",
        "create_gmail_draft",
        "replace_google_doc_body",
        "create_gmail_draft",
    ]
    assert len(mcp.docs) == 1
    assert second["doc_id"] == first["doc_id"]
    assert second["draft_id"] != first["draft_id"]
    assert second["last_step"] == "complete"


def test_local_rerun_same_week_keeps_doc_id(tmp_path: Path) -> None:
    week = _local_pass(tmp_path)
    mcp = FakeMcp()
    _agent_deliver(tmp_path, mcp)
    doc_id = _record(tmp_path, week)["doc_id"]

    _local_pass(tmp_path)
    assert _record(tmp_path, week)["doc_id"] == doc_id

    _agent_deliver(tmp_path, mcp)
    assert mcp.tools()[-2:] == ["replace_google_doc_body", "create_gmail_draft"]
    assert len(mcp.docs) == 1


def test_run_deliver_mode_rerun_updates_same_doc(tmp_path: Path) -> None:
    """`run.py --mode deliver` twice in one week: second payload is an update."""
    cfg = _config()
    first = run_pipeline(
        config=cfg, mode="deliver", project_root=tmp_path, export_file=EXPORT,
        run_date=RUN_DATE, use_llm=False,
    )
    payload = json.loads(first.delivery_payload_path.read_text(encoding="utf-8"))
    assert payload["docs"]["action"] == "create"
    deliver.record_doc(
        doc_id="abc123def456",
        doc_url="https://docs.google.com/document/d/abc123def456/edit",
        root=tmp_path,
        config=cfg,
    )
    deliver.record_draft(draft_id="r-1", root=tmp_path)

    second = run_pipeline(
        config=cfg, mode="deliver", project_root=tmp_path, export_file=EXPORT,
        run_date=RUN_DATE, use_llm=False,
    )
    payload = json.loads(second.delivery_payload_path.read_text(encoding="utf-8"))
    assert payload["docs"]["action"] == "update"
    assert payload["docs"]["document_id"] == "abc123def456"


# --- Deliver-only resume without refetch (EC-DEL-12) ---


def test_deliver_only_uses_existing_artifacts(tmp_path: Path, monkeypatch) -> None:
    _local_pass(tmp_path)
    note = _note(tmp_path)

    def _boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("pipeline stage called during deliver-only")

    for name in ("src.fetch.fetch_reviews", "src.ingest.ingest", "src.compose.compose"):
        monkeypatch.setattr(name, _boom)
    mcp = FakeMcp()
    _agent_deliver(tmp_path, mcp)
    (_, doc), = mcp.docs.items()
    assert doc["body"] == note


# --- Verify + scope ---


def test_verify_doc_body(tmp_path: Path) -> None:
    _local_pass(tmp_path)
    note = _note(tmp_path)
    assert deliver.verify_doc_body(note, root=tmp_path)
    assert deliver.verify_doc_body(note.replace("\n", "\r\n"), root=tmp_path)
    assert not deliver.verify_doc_body(note + "x", root=tmp_path)


def test_privacy_guard_rejects_source_id_in_text() -> None:
    pulse = {"quotes": [{"source_id": "abcdef0123"}]}
    with pytest.raises(DeliverError, match="contains_source_id"):
        deliver.assert_stakeholder_text_clean("quote abcdef0123", pulse, label="draft")
    with pytest.raises(DeliverError, match="identifier_pattern"):
        deliver.assert_stakeholder_text_clean("mail me at a@b.com", {"quotes": []}, label="draft")


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_src_has_no_google_http_client() -> None:
    banned = ("googleapiclient", "google.oauth2", "google.auth", "google_auth_oauthlib", "httplib2")
    for path in (ROOT / "src").glob("*.py"):
        for name in _imported_modules(path):
            assert not any(name == b or name.startswith(b + ".") for b in banned), (path.name, name)


def test_config_has_no_credentials() -> None:
    text = (ROOT / "config" / "pipeline.yaml").read_text(encoding="utf-8").lower()
    for needle in ("client_secret", "refresh_token", "access_token", "bearer ", "password"):
        assert needle not in text
