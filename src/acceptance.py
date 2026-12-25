"""
Phase 8 acceptance: score one delivered week against the definition of done.

Python never calls Google. The agent reads the Doc back through the Docs MCP
tool (get_google_doc), saves the body to a file, and passes it here. The draft
body is the exact payload handed to Gmail, archived by `deliver.py record-draft`
under data/runs/{week}.draft.json.

  python src/acceptance.py --doc-body-file data/runs/2026-W52.doc.txt \
      --doc-title "Groww weekly pulse — 2026-W52"

Writes data/runs/{week}.acceptance.json. Exit 0 only when every automated
check passes. Human items (EV-QUAL, "draft not sent" in the mailbox) are listed
as pending for the operator.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Optional, Sequence

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.compose import PULSE_JSON_FILENAME, PULSE_TXT_FILENAME
from src.config import MAX_WINDOW_WEEKS, MIN_WINDOW_WEEKS, PipelineConfig, load_config
from src.deliver import (
    DeliverError,
    assert_stakeholder_text_clean,
    doc_title,
    draft_audit_path,
    draft_body,
    draft_html,
    email_subject,
    iso_week_key,
    load_note_markdown,
    load_run_record,
    note_sha256,
)
from src.note_markdown import html_visible_text
from src.ingest import PROCESSED_FILENAME as WINDOWED_FILENAME
from src.privacy import REDACTED_FILENAME, contains_identifier_pattern
from src.records import Pulse, Review
from src.themes import THEMED_FILENAME
from src.validate import validate

EXPECTED_PACKAGE_ID = "com.nextbillion.groww"
RUNBOOK_PATH = Path("docs") / "runbook.md"
RUNBOOK_REQUIRED = (
    "src/run.py --mode local",
    "src/run.py --mode deliver",
    "src/deliver.py prepare",
    "src/deliver.py record-doc",
    "src/deliver.py record-draft",
    "src/acceptance.py",
)
FORBIDDEN_IMPORT_PREFIXES = ("googleapiclient", "google.oauth2", "google.auth", "google_auth_oauthlib", "httplib2")
FORBIDDEN_SOURCE_STRINGS = ("googleapis.com", "oauth2.googleapis", "gmail.googleapis", "docs.googleapis")
SECRET_PATTERNS = (
    re.compile(r"gsk_[A-Za-z0-9]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ya29\.[A-Za-z0-9_-]{20,}"),
    re.compile(r"(?i)client_secret\s*[:=]"),
    re.compile(r"(?i)refresh_token\s*[:=]"),
)
PLACEHOLDER_RECIPIENT = re.compile(r"(?i)(example\.(com|org)|placeholder|changeme|your[._-]?email)")

HUMAN_ITEMS = (
    ("EV-QUAL-01", "Each quote's source review fits the theme named on that quote."),
    ("EV-QUAL-02", "Each quote is representative of its theme."),
    ("EV-QUAL-03", "Each action is a concrete next step for Product, Support, or Leadership."),
    ("EV-QUAL-04", "The Doc can be scanned in about a minute (restate 3 themes, quotes, actions)."),
    ("EV-DEL-04", "The Gmail draft is still in Drafts (not in Sent) with the recorded To and subject."),
    ("EV-DEL-03", "The Doc opened in a browser shows the same text as pulse.txt, with headings, bold, and lists."),
)


class AcceptanceError(ValueError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class Check:
    name: str
    evals: tuple[str, ...]
    passed: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "evals": list(self.evals), "passed": self.passed, "detail": self.detail}


@dataclass
class AcceptanceReport:
    week: str
    checks: list[Check] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(check.passed for check in self.checks)

    def add(self, name: str, evals: Sequence[str], passed: bool, detail: str = "") -> None:
        self.checks.append(Check(name=name, evals=tuple(evals), passed=passed, detail=detail))

    def to_dict(self) -> dict[str, Any]:
        return {
            "week": self.week,
            "automated_result": "pass" if self.passed else "fail",
            "checks": [check.to_dict() for check in self.checks],
            "human_pending": [{"eval": eid, "item": text, "result": "pending"} for eid, text in HUMAN_ITEMS],
        }


def _normalize(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").split("\n")).strip()


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise AcceptanceError(f"missing:{path.as_posix()}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise AcceptanceError(f"invalid_json_object:{path.as_posix()}")
    return payload


def _spot_check(text: str, pulse: dict[str, Any], label: str) -> Optional[str]:
    try:
        assert_stakeholder_text_clean(text, pulse, label=label)
    except DeliverError as exc:
        return exc.reason
    return None


def _check_config(report: AcceptanceReport, cfg: PipelineConfig) -> None:
    problems = []
    if cfg.package_id != EXPECTED_PACKAGE_ID:
        problems.append(f"package_id={cfg.package_id}")
    if not MIN_WINDOW_WEEKS <= cfg.window_weeks <= MAX_WINDOW_WEEKS:
        problems.append(f"window_weeks={cfg.window_weeks}")
    if not cfg.recipient or PLACEHOLDER_RECIPIENT.search(cfg.recipient):
        problems.append("recipient_placeholder")
    report.add(
        "config_ready",
        ("EV-DEL-00", "EV-GATE-01"),
        not problems,
        ", ".join(problems) or f"{cfg.package_id}, window_weeks={cfg.window_weeks}, recipient set",
    )


def _check_export(report: AcceptanceReport, root: Path, windowed: dict[str, Any]) -> None:
    problems = []
    export_path = str(windowed.get("export_path") or "").replace("\\", "/")
    if "tests/fixtures" in export_path or "/data/inbox/" not in f"/{export_path}":
        problems.append(f"export_not_from_inbox:{export_path or 'unknown'}")
    if windowed.get("short_export"):
        problems.append("short_export")
    start = windowed.get("earliest_kept") or windowed.get("window_start")
    end = windowed.get("latest_kept") or windowed.get("window_end")
    weeks = 0.0
    if start and end:
        weeks = (date.fromisoformat(end) - date.fromisoformat(start)).days / 7.0
        max_weeks = windowed.get("window_weeks") or MAX_WINDOW_WEEKS
        if not (MIN_WINDOW_WEEKS <= weeks <= max_weeks):
            problems.append(f"kept_span_{weeks:.1f}_weeks")
    else:
        problems.append("window_dates_missing")
    report.add(
        "export_and_window",
        ("EV-GATE-02", "EV-GATE-04"),
        not problems,
        ", ".join(problems) or f"{export_path}: {start} to {end} ({weeks:.1f} weeks)",
    )


def _check_gate(
    report: AcceptanceReport,
    cfg: PipelineConfig,
    note: str,
    pulse_raw: dict[str, Any],
    themed: dict[str, Any],
) -> None:
    pulse = Pulse.from_dict(pulse_raw)
    reviews = [Review.from_dict(item) for item in themed.get("reviews") or []]
    gate = validate(note, pulse, reviews, config=cfg, delivery_payload={"note_ready": True})
    report.add(
        "gate_rerun_on_artifacts",
        ("EV-GATE-06", "EV-GATE-07", "EV-GATE-08", "EV-GATE-09", "EV-GATE-10", "EV-GATE-11"),
        gate.passed,
        "; ".join(gate.failed_rules)
        or f"{len(pulse.themes)} themes, {len(pulse.quotes)} quotes, {len(pulse.actions)} actions, "
        f"{pulse.word_count} words",
    )


def _check_processed_privacy(report: AcceptanceReport, root: Path, cfg: PipelineConfig) -> None:
    processed = root / "data" / "processed"
    problems = []
    identity = {name.lower() for name in cfg.identity_columns}
    for path in sorted(processed.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            continue
        for item in payload.get("reviews") or []:
            leaked = identity & {str(key).lower() for key in item}
            if leaked:
                problems.append(f"{path.name}:identity_column:{sorted(leaked)[0]}")
                break
        if path.name in (REDACTED_FILENAME, THEMED_FILENAME):
            for item in payload.get("reviews") or []:
                text = f"{item.get('title') or ''} {item.get('text') or ''}"
                if contains_identifier_pattern(text):
                    problems.append(f"{path.name}:identifier_pattern:{item.get('id')}")
                    break
    report.add(
        "processed_data_privacy",
        ("EV-GATE-03", "EV-GATE-05"),
        not problems,
        ", ".join(problems) or "no identity columns; redacted and themed text clean",
    )


def _check_doc(
    report: AcceptanceReport,
    cfg: PipelineConfig,
    week: str,
    note: str,
    pulse: dict[str, Any],
    doc_body_text: Optional[str],
    doc_title_text: Optional[str],
) -> None:
    if doc_body_text is None:
        report.add("doc_matches_note", ("EV-DEL-03",), False, "doc body not provided (--doc-body-file)")
    else:
        same = _normalize(doc_body_text) == _normalize(note)
        report.add("doc_matches_note", ("EV-DEL-03",), same, "Doc body equals pulse.txt" if same else "Doc body differs")
        leak = _spot_check(doc_body_text, pulse, "doc")
        report.add("spot_check_doc", ("EV-DEL-08",), leak is None, leak or "no identifier or source_id")
    expected = doc_title(cfg, week)
    if doc_title_text is None:
        report.add("doc_title_template", ("EV-DEL-08",), False, "doc title not provided (--doc-title)")
    else:
        ok = doc_title_text.strip() == expected
        report.add("doc_title_template", ("EV-DEL-08",), ok, doc_title_text.strip() if ok else f"expected {expected!r}")


def _check_draft(
    report: AcceptanceReport,
    root: Path,
    cfg: PipelineConfig,
    week: str,
    note: str,
    pulse: dict[str, Any],
    doc_url: Optional[str],
    draft_id: Optional[str],
) -> None:
    path = draft_audit_path(root, week)
    if not path.is_file():
        report.add("draft_payload", ("EV-DEL-04",), False, f"missing {path.relative_to(root).as_posix()}")
        return
    audit = json.loads(path.read_text(encoding="utf-8"))
    body = str(audit.get("body") or "")
    problems = []
    if audit.get("draft_id") != draft_id:
        problems.append("draft_id_differs_from_run_record")
    if audit.get("to") != [cfg.recipient]:
        problems.append(f"to={audit.get('to')}")
    if audit.get("subject") != email_subject(cfg, week):
        problems.append(f"subject={audit.get('subject')!r}")
    full = draft_body(note, doc_url or "")
    short = draft_body(note, doc_url or "", short=True, week=week)
    if not doc_url or body not in (full, short):
        problems.append("body_is_not_note_plus_doc_url")
    html_body = audit.get("html_body")
    try:
        expected_html = draft_html(load_note_markdown(root), doc_url or "", short=body != full)
    except DeliverError:
        expected_html = "missing pulse.md"
    if html_body != expected_html:
        problems.append("html_body_is_not_pulse_md")
    report.add(
        "draft_payload",
        ("EV-DEL-04", "EV-DEL-08"),
        not problems,
        ", ".join(problems)
        or f"to {cfg.recipient}, subject matches template, body = note + Doc URL"
        + (", HTML part = pulse.md" if html_body else ""),
    )
    visible = html_visible_text(str(html_body or ""))
    leak = _spot_check(f"{body}\n{visible}".replace(doc_url or "", ""), pulse, "draft")
    report.add("spot_check_draft", ("EV-DEL-08",), leak is None, leak or "no identifier or source_id")


def _check_run_record(report: AcceptanceReport, root: Path, week: str, note: str) -> tuple[Optional[str], Optional[str]]:
    record = load_run_record(root, week)
    if record is None:
        report.add("run_record_audit", ("EV-DEL-05",), False, f"no data/runs/{week}.json")
        return None, None
    problems = []
    if record.mode != "deliver":
        problems.append(f"mode={record.mode}")
    if record.gate_result != "pass":
        problems.append(f"gate_result={record.gate_result}")
    if not record.started_at or not record.finished_at:
        problems.append("timestamps_missing")
    if not record.doc_url or not record.doc_id:
        problems.append("doc_url_missing")
    if not record.draft_id:
        problems.append("draft_id_missing")
    if record.last_step != "complete":
        problems.append(f"last_step={record.last_step}")
    if record.note_sha256 != note_sha256(note):
        problems.append("pulse_txt_changed_since_gate")
    try:
        if record.note_md_sha256 != note_sha256(load_note_markdown(root)):
            problems.append("pulse_md_changed_since_gate")
    except DeliverError:
        problems.append("pulse_md_missing")
    report.add(
        "run_record_audit",
        ("EV-DEL-05",),
        not problems,
        ", ".join(problems) or f"doc {record.doc_url}, draft {record.draft_id}",
    )
    return record.doc_url, record.draft_id


def find_google_clients(src_dir: Path) -> list[str]:
    """Imports or endpoints of a Google OAuth/REST client anywhere in src/."""
    hits: list[str] = []
    for path in sorted(src_dir.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if any(name == p or name.startswith(p + ".") for p in FORBIDDEN_IMPORT_PREFIXES):
                    hits.append(f"{path.name}:import {name}")
            # This module's own FORBIDDEN_SOURCE_STRINGS would otherwise match itself.
            if path.resolve() == Path(__file__).resolve():
                continue
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if any(marker in node.value for marker in FORBIDDEN_SOURCE_STRINGS):
                    hits.append(f"{path.name}:endpoint")
    return hits


def find_secrets(paths: Sequence[Path]) -> list[str]:
    hits: list[str] = []
    for path in paths:
        files = sorted(path.rglob("*")) if path.is_dir() else [path]
        for file in files:
            if not file.is_file() or file.suffix not in {".py", ".yaml", ".yml", ".md", ".toml", ".json"}:
                continue
            text = file.read_text(encoding="utf-8", errors="ignore")
            if any(pattern.search(text) for pattern in SECRET_PATTERNS):
                hits.append(file.name)
    return hits


def _check_repo(report: AcceptanceReport, root: Path) -> None:
    clients = find_google_clients(root / "src")
    report.add(
        "no_google_oauth_or_rest_client",
        ("EV-DEL-01", "EV-DEL-06"),
        not clients,
        ", ".join(clients) or "src/ has no Google OAuth/REST client",
    )
    secrets = find_secrets([root / "config", root / "src", root / "docs"])
    report.add(
        "no_credentials_in_repo",
        ("EV-DEL-06",),
        not secrets,
        ", ".join(secrets) or "no token or client secret in config/, src/, docs/",
    )
    runbook = root / RUNBOOK_PATH
    if not runbook.is_file():
        report.add("operator_runbook", ("EV-DEL-08",), False, f"missing {RUNBOOK_PATH.as_posix()}")
        return
    text = runbook.read_text(encoding="utf-8")
    missing = [cmd for cmd in RUNBOOK_REQUIRED if cmd not in text]
    if "never" not in text.lower() or "send" not in text.lower():
        missing.append("never-sent statement")
    report.add(
        "operator_runbook",
        ("EV-DEL-08",),
        not missing,
        ("missing: " + ", ".join(missing)) if missing else "local, deliver, resume, and never-sent covered",
    )


def run_acceptance(
    *,
    root: Optional[Path] = None,
    config: Optional[PipelineConfig] = None,
    doc_body_text: Optional[str] = None,
    doc_title_text: Optional[str] = None,
    write_report: bool = True,
) -> AcceptanceReport:
    root = root or _ROOT
    cfg = config or load_config()
    out = root / "data" / "out"
    processed = root / "data" / "processed"

    txt_path = out / PULSE_TXT_FILENAME
    if not txt_path.is_file():
        raise AcceptanceError("missing:data/out/pulse.txt")
    note = txt_path.read_text(encoding="utf-8")
    pulse = _read_json(out / PULSE_JSON_FILENAME)
    week = iso_week_key(date.fromisoformat(pulse["window_end"]))

    report = AcceptanceReport(week=week)
    _check_config(report, cfg)
    _check_export(report, root, _read_json(processed / WINDOWED_FILENAME))
    _check_gate(report, cfg, note, pulse, _read_json(processed / THEMED_FILENAME))
    _check_processed_privacy(report, root, cfg)
    leak = _spot_check(note, pulse, "note")
    report.add("spot_check_note", ("EV-GATE-06", "EV-DEL-08"), leak is None, leak or "no identifier or source_id")
    doc_url, draft_id = _check_run_record(report, root, week, note)
    _check_doc(report, cfg, week, note, pulse, doc_body_text, doc_title_text)
    _check_draft(report, root, cfg, week, note, pulse, doc_url, draft_id)
    _check_repo(report, root)

    if write_report:
        path = root / "data" / "runs" / f"{week}.acceptance.json"
        path.write_text(json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Groww weekly pulse — Phase 8 acceptance and privacy spot-check.")
    parser.add_argument("--doc-body-file", type=Path, help="Doc body read back via the Docs MCP tool.")
    parser.add_argument("--doc-title", help="Doc title read back via the Docs MCP tool.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(list(argv) if argv is not None else None)
    body = args.doc_body_file.read_text(encoding="utf-8") if args.doc_body_file else None
    try:
        report = run_acceptance(doc_body_text=body, doc_title_text=args.doc_title)
    except AcceptanceError as exc:
        print(f"acceptance stopped: {exc.reason}", file=sys.stderr)
        return 1
    for check in report.checks:
        print(f"[{'PASS' if check.passed else 'FAIL'}] {check.name} ({', '.join(check.evals)}): {check.detail}")
    print(f"\nautomated acceptance for {report.week}: {'PASS' if report.passed else 'FAIL'}")
    print("operator still marks these by hand:")
    for eid, text in HUMAN_ITEMS:
        print(f"  - {eid}: {text}")
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
