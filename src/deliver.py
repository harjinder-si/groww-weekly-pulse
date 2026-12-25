"""
Phase 7 delivery bookkeeping: Docs + Gmail via MCP, driven by the agent.

Python never calls Google. It checks the gate, writes the exact payload the agent
passes to the MCP tools (data/out/delivery.json), and records the ids the tools
return into data/runs/{week}.json.

Agent loop:
  1. python src/deliver.py prepare
       step "docs":  call create_google_doc (action create) or
                     replace_google_doc_body (action update) with docs.title/body
                     and format="markdown" (body is pulse.md)
       step "gmail": skip to 3 (draft-only resume)
  2. python src/deliver.py record-doc --doc-id ID --doc-url URL
       (on a Docs error: record-doc-failed --reason ...; stop, no draft)
  3. call create_gmail_draft with gmail.to/subject/body/html_body from delivery.json
  4. python src/deliver.py record-draft --draft-id ID
       (on a Gmail error: record-draft-failed --reason ...; doc ids stay)

Never call send, send-draft, schedule, or forward tools.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.compose import PULSE_JSON_FILENAME, PULSE_MD_FILENAME, PULSE_TXT_FILENAME
from src.config import PipelineConfig, load_config
from src.note_markdown import html_visible_text, plain_text, render_html
from src.privacy import contains_identifier_pattern
from src.records import RunRecord

DELIVERY_FILENAME = "delivery.json"
FORBIDDEN_TOOLS = ("send_email", "send_draft", "schedule_send", "forward_email")

STEP_DOCS_PENDING = "docs_pending"
STEP_DOCS_DONE = "docs_done"
STEP_DOCS_FAILED = "docs_failed"
STEP_GMAIL_FAILED = "gmail_failed"
STEP_COMPLETE = "complete"

# States in which Docs already returned real ids and only the draft remains.
_DRAFT_ONLY_STEPS = frozenset({STEP_DOCS_DONE, STEP_GMAIL_FAILED})

_DOC_URL_RE = re.compile(r"^https://docs\.google\.com/document/d/([A-Za-z0-9_-]+)(?:[/?#].*)?$")


class DeliverError(ValueError):
    """Delivery refused or a recorded result was inconsistent."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class DeliveryPayload:
    week: str
    step: str
    docs: Optional[dict[str, Any]]
    gmail: Optional[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "week": self.week,
            "step": self.step,
            "docs": self.docs,
            "gmail": self.gmail,
            "forbidden_tools": list(FORBIDDEN_TOOLS),
        }


def _project_root() -> Path:
    return _ROOT


def _out_dir(root: Path) -> Path:
    return root / "data" / "out"


def _run_path(root: Path, week: str) -> Path:
    return root / "data" / "runs" / f"{week}.json"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def note_sha256(note_text: str) -> str:
    return hashlib.sha256(note_text.encode("utf-8")).hexdigest()


def iso_week_key(value: date) -> str:
    iso = value.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def load_run_record(root: Path, week: str) -> Optional[RunRecord]:
    path = _run_path(root, week)
    if not path.is_file():
        return None
    return RunRecord.from_dict(json.loads(path.read_text(encoding="utf-8")))


def save_run_record(root: Path, record: RunRecord) -> Path:
    path = _run_path(root, record.week)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record.to_dict(), indent=2) + "\n", encoding="utf-8")
    return path


def _load_artifacts(root: Path) -> tuple[str, dict[str, Any]]:
    out = _out_dir(root)
    txt_path = out / PULSE_TXT_FILENAME
    json_path = out / PULSE_JSON_FILENAME
    if not txt_path.is_file() or not json_path.is_file():
        raise DeliverError("gate_not_passed:artifacts_missing")
    note = txt_path.read_text(encoding="utf-8")
    pulse = json.loads(json_path.read_text(encoding="utf-8"))
    return note, pulse


def load_note_markdown(root: Path) -> str:
    path = _out_dir(root) / PULSE_MD_FILENAME
    if not path.is_file():
        raise DeliverError("gate_not_passed:artifacts_missing")
    return path.read_text(encoding="utf-8")


def _week_from_pulse(pulse: dict[str, Any]) -> str:
    try:
        return iso_week_key(date.fromisoformat(pulse["window_end"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise DeliverError("gate_not_passed:pulse_json_invalid") from exc


def assert_stakeholder_text_clean(text: str, pulse: dict[str, Any], *, label: str) -> None:
    """No source_id (key or value) and no identifier pattern in Doc/draft text."""
    if "source_id" in text:
        raise DeliverError(f"privacy:{label}_contains_source_id")
    for quote in pulse.get("quotes") or []:
        source_id = str(quote.get("source_id") or "")
        if source_id and source_id in text:
            raise DeliverError(f"privacy:{label}_contains_source_id")
    if contains_identifier_pattern(text):
        raise DeliverError(f"privacy:{label}_identifier_pattern")


def check_gate(root: Path) -> tuple[str, str, dict[str, Any], RunRecord]:
    """Return (week, note, pulse, record) or refuse delivery (EC-DEL-11)."""
    note, pulse = _load_artifacts(root)
    week = _week_from_pulse(pulse)
    record = load_run_record(root, week)
    if record is None:
        raise DeliverError(f"gate_not_passed:no_run_record:{week}")
    if record.gate_result != "pass":
        raise DeliverError(f"gate_not_passed:gate_result_{record.gate_result}")
    if not record.note_sha256:
        raise DeliverError("gate_not_passed:no_note_fingerprint")
    if record.note_sha256 != note_sha256(note):
        raise DeliverError("gate_not_passed:pulse_txt_changed_since_gate")
    markdown = load_note_markdown(root)
    if not record.note_md_sha256:
        raise DeliverError("gate_not_passed:no_note_fingerprint")
    if record.note_md_sha256 != note_sha256(markdown) or plain_text(markdown) != note:
        raise DeliverError("gate_not_passed:pulse_md_changed_since_gate")
    if record.window_end and record.window_end.isoformat() != pulse.get("window_end"):
        raise DeliverError("gate_not_passed:pulse_json_week_mismatch")
    assert_stakeholder_text_clean(note, pulse, label="note")
    return week, note, pulse, record


def doc_title(config: PipelineConfig, week: str) -> str:
    return config.doc_title_template.format(week=week)


def email_subject(config: PipelineConfig, week: str) -> str:
    return config.email_subject_template.format(week=week)


def draft_body(note: str, doc_url: str, *, short: bool = False, week: str = "") -> str:
    """Full: note, blank line, URL on its own line. Short: one pointer sentence + URL."""
    if short:
        return f"This week's Groww review pulse ({week}) is in the Google Doc below.\n{doc_url}\n"
    return f"{note.rstrip()}\n\n{doc_url}\n"


def draft_html(markdown: str, doc_url: str, *, short: bool = False) -> Optional[str]:
    """HTML part of the full draft (same note as pulse.md); the short draft is plain only."""
    return None if short else render_html(markdown, doc_url)


def _gmail_section(
    config: PipelineConfig,
    week: str,
    note: str,
    doc_url: str,
    pulse: dict[str, Any],
    *,
    short: bool,
    root: Path,
) -> dict[str, Any]:
    body = draft_body(note, doc_url, short=short, week=week)
    # The Doc id inside the URL can look like a long hex token; scan the rest.
    assert_stakeholder_text_clean(body.replace(doc_url, ""), pulse, label="draft")
    section: dict[str, Any] = {
        "tool": "create_gmail_draft",
        "to": [config.recipient],
        "subject": email_subject(config, week),
        "body": body,
    }
    html_body = draft_html(load_note_markdown(root), doc_url, short=short)
    if html_body is not None:
        visible = html_visible_text(html_body).replace(doc_url, "")
        assert_stakeholder_text_clean(visible, pulse, label="draft_html")
        section["html_body"] = html_body
    return section


def _write_payload(root: Path, payload: DeliveryPayload) -> Path:
    path = _out_dir(root) / DELIVERY_FILENAME
    path.write_text(json.dumps(payload.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def prepare(
    *,
    root: Optional[Path] = None,
    config: Optional[PipelineConfig] = None,
    short_body: bool = False,
) -> tuple[DeliveryPayload, Path]:
    """Gate-check the existing artifacts and write the next MCP payload.

    No refetch or recompose. Draft-only when Docs already succeeded for this week
    and the draft is still missing; otherwise update the stored doc or create one.
    """
    root = root or _project_root()
    cfg = config or load_config()
    week, note, pulse, record = check_gate(root)

    record.mode = "deliver"
    record.failed_rules = []

    if record.last_step in _DRAFT_ONLY_STEPS and record.doc_id and record.doc_url:
        gmail = _gmail_section(cfg, week, note, record.doc_url, pulse, short=short_body, root=root)
        payload = DeliveryPayload(week=week, step="gmail", docs=None, gmail=gmail)
        record.last_step = STEP_DOCS_DONE
    else:
        action = "update" if record.doc_id else "create"
        docs: dict[str, Any] = {
            "action": action,
            "tool": "replace_google_doc_body" if action == "update" else "create_google_doc",
            "document_id": record.doc_id,
            "title": doc_title(cfg, week),
            "format": "markdown",
            "body": load_note_markdown(root),
        }
        payload = DeliveryPayload(week=week, step="docs", docs=docs, gmail=None)
        record.started_at = _utc_now_iso()
        record.finished_at = None
        record.last_step = STEP_DOCS_PENDING

    save_run_record(root, record)
    return payload, _write_payload(root, payload)


def _validated_doc_url(doc_id: str, doc_url: str) -> str:
    match = _DOC_URL_RE.match(doc_url.strip())
    if not match or match.group(1) != doc_id:
        raise DeliverError("docs:url_does_not_match_doc_id")
    return doc_url.strip()


def record_doc(
    *,
    doc_id: str,
    doc_url: str,
    root: Optional[Path] = None,
    config: Optional[PipelineConfig] = None,
    short_body: bool = False,
) -> tuple[DeliveryPayload, Path]:
    """Store the ids Docs returned (before drafting) and write the draft payload."""
    root = root or _project_root()
    cfg = config or load_config()
    week, note, pulse, record = check_gate(root)
    if record.last_step != STEP_DOCS_PENDING:
        raise DeliverError(f"docs:not_pending:{record.last_step}")
    doc_id = doc_id.strip()
    if not doc_id:
        raise DeliverError("docs:empty_doc_id")
    if record.doc_id and record.doc_id != doc_id:
        raise DeliverError("docs:doc_id_changed_on_update")
    url = _validated_doc_url(doc_id, doc_url)

    record.doc_id = doc_id
    record.doc_url = url
    record.last_step = STEP_DOCS_DONE
    save_run_record(root, record)

    gmail = _gmail_section(cfg, week, note, url, pulse, short=short_body, root=root)
    payload = DeliveryPayload(week=week, step="gmail", docs=None, gmail=gmail)
    return payload, _write_payload(root, payload)


def record_doc_failed(*, reason: str, root: Optional[Path] = None) -> RunRecord:
    """Docs failed: no draft; keep only ids Docs returned earlier, never a new URL."""
    root = root or _project_root()
    _, _, _, record = check_gate(root)
    if record.last_step != STEP_DOCS_PENDING:
        raise DeliverError(f"docs:not_pending:{record.last_step}")
    record.last_step = STEP_DOCS_FAILED
    record.failed_rules = [f"docs_failed:{reason}"]
    record.finished_at = _utc_now_iso()
    save_run_record(root, record)
    _clear_payload(root)
    return record


def record_draft(*, draft_id: str, root: Optional[Path] = None) -> RunRecord:
    root = root or _project_root()
    _, _, _, record = check_gate(root)
    if record.last_step != STEP_DOCS_DONE or not record.doc_id or not record.doc_url:
        raise DeliverError(f"gmail:docs_not_done:{record.last_step}")
    draft_id = draft_id.strip()
    if not draft_id:
        raise DeliverError("gmail:empty_draft_id")
    record.draft_id = draft_id
    record.mode = "deliver"
    record.last_step = STEP_COMPLETE
    record.failed_rules = []
    record.finished_at = _utc_now_iso()
    save_run_record(root, record)
    _archive_draft(root, record)
    _clear_payload(root)
    return record


def draft_audit_path(root: Path, week: str) -> Path:
    return root / "data" / "runs" / f"{week}.draft.json"


def _archive_draft(root: Path, record: RunRecord) -> None:
    """Keep the exact To/subject/body handed to Gmail for the Phase 8 spot-check."""
    path = _out_dir(root) / DELIVERY_FILENAME
    if not path.is_file():
        return
    gmail = json.loads(path.read_text(encoding="utf-8")).get("gmail")
    if not gmail:
        return
    audit = {
        "week": record.week,
        "draft_id": record.draft_id,
        "to": gmail.get("to"),
        "subject": gmail.get("subject"),
        "body": gmail.get("body"),
        "html_body": gmail.get("html_body"),
        "recorded_at": record.finished_at,
    }
    draft_audit_path(root, record.week).write_text(
        json.dumps(audit, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def record_draft_failed(*, reason: str, root: Optional[Path] = None) -> RunRecord:
    """Gmail failed after Docs: keep doc ids so a draft-only resume reuses them."""
    root = root or _project_root()
    _, _, _, record = check_gate(root)
    if record.last_step != STEP_DOCS_DONE:
        raise DeliverError(f"gmail:docs_not_done:{record.last_step}")
    record.last_step = STEP_GMAIL_FAILED
    record.failed_rules = [f"gmail_failed:{reason}"]
    record.finished_at = _utc_now_iso()
    save_run_record(root, record)
    _clear_payload(root)
    return record


def verify_doc_body(doc_body: str, *, root: Optional[Path] = None) -> bool:
    """True when the body read back from the Doc equals pulse.txt (pulse.md without its markers)."""
    root = root or _project_root()
    note, _ = _load_artifacts(root)
    return doc_body.replace("\r\n", "\n") == note.replace("\r\n", "\n")


def _clear_payload(root: Path) -> None:
    path = _out_dir(root) / DELIVERY_FILENAME
    if path.exists():
        path.unlink()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Groww weekly pulse — Phase 7 delivery bookkeeping (MCP calls are made by the agent).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    prep = sub.add_parser("prepare", help="Gate-check artifacts and write data/out/delivery.json.")
    prep.add_argument("--short-body", action="store_true", help="Draft = one pointer sentence + URL.")

    doc = sub.add_parser("record-doc", help="Store doc_id/doc_url returned by Docs.")
    doc.add_argument("--doc-id", required=True)
    doc.add_argument("--doc-url", required=True)
    doc.add_argument("--short-body", action="store_true")

    doc_fail = sub.add_parser("record-doc-failed", help="Docs call failed; no draft.")
    doc_fail.add_argument("--reason", required=True)

    draft = sub.add_parser("record-draft", help="Store draft_id returned by Gmail.")
    draft.add_argument("--draft-id", required=True)

    draft_fail = sub.add_parser("record-draft-failed", help="Gmail failed after Docs.")
    draft_fail.add_argument("--reason", required=True)

    verify = sub.add_parser("verify-doc", help="Compare a Doc body file with pulse.txt.")
    verify.add_argument("--body-file", type=Path, required=True)

    sub.add_parser("status", help="Print the current week's run record.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(list(argv) if argv is not None else None)
    root = _project_root()
    try:
        if args.command == "prepare":
            payload, path = prepare(root=root, short_body=args.short_body)
            print(f"delivery payload ({payload.step}) for {payload.week}: {path}")
        elif args.command == "record-doc":
            payload, path = record_doc(
                doc_id=args.doc_id, doc_url=args.doc_url, root=root, short_body=args.short_body
            )
            print(f"doc recorded; draft payload for {payload.week}: {path}")
        elif args.command == "record-doc-failed":
            record = record_doc_failed(reason=args.reason, root=root)
            print(f"recorded {record.last_step} for {record.week}; no draft created")
        elif args.command == "record-draft":
            record = record_draft(draft_id=args.draft_id, root=root)
            print(f"delivery complete for {record.week}: doc {record.doc_url} draft {record.draft_id}")
        elif args.command == "record-draft-failed":
            record = record_draft_failed(reason=args.reason, root=root)
            print(f"recorded {record.last_step} for {record.week}; rerun prepare for a draft-only resume")
        elif args.command == "verify-doc":
            body = args.body_file.read_text(encoding="utf-8")
            ok = verify_doc_body(body, root=root)
            print("doc body matches pulse.txt" if ok else "doc body DIFFERS from pulse.txt")
            return 0 if ok else 1
        elif args.command == "status":
            _, pulse = _load_artifacts(root)
            record = load_run_record(root, _week_from_pulse(pulse))
            print(json.dumps(record.to_dict() if record else None, indent=2))
    except DeliverError as exc:
        print(f"deliver refused: {exc.reason}", file=sys.stderr)
        if exc.reason.startswith("gate_not_passed"):
            print("run `python src/run.py --mode local` first", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
