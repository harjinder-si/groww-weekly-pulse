"""Read and update local pulse artifacts for the operator and stakeholder UIs.

Python never calls Google. Delivery bookkeeping still goes through src/deliver.py.
Stakeholder payloads never include quote source_id or review identity fields.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from src.acceptance import HUMAN_ITEMS
from src.compose import PULSE_JSON_FILENAME, PULSE_MD_FILENAME, PULSE_TXT_FILENAME
from src.config import (
    ALLOWED_RUN_MODES,
    DEFAULT_CONFIG_PATH,
    MAX_WINDOW_WEEKS,
    MIN_WINDOW_WEEKS,
    ConfigError,
    PipelineConfig,
    load_config,
    validate_raw_config,
)
from src.deliver import (
    DELIVERY_FILENAME,
    STEP_COMPLETE,
    STEP_DOCS_DONE,
    STEP_DOCS_FAILED,
    STEP_DOCS_PENDING,
    STEP_GMAIL_FAILED,
    DeliverError,
    check_gate,
    iso_week_key,
    load_run_record,
)
from src.delivery_job import job_is_active, load_job, scores_fit
from src.ingest import PROCESSED_FILENAME as WINDOWED_FILENAME
from src.privacy import REDACTED_FILENAME
from src.actions import OWNER_BY_THEME
from src.records import Pulse, Review
from src.themes import CLUSTERS_FILENAME, CODEBOOK, THEMED_FILENAME, UNTHEMED
from src.validate import validate

EDITABLE_CONFIG_KEYS = ("window_weeks", "recipient", "default_run_mode", "llm.enabled")
QUALITY_RESULTS = frozenset({"pending", "fit", "unfit", "pass", "fail"})
REVIEW_PAGE_SIZE = 25
IDENTITY_KEYS = frozenset(
    {
        "Reviewer Name",
        "Profile Name",
        "Device Id",
        "User Id",
        "Author Id",
        "reviewer_name",
        "profile_name",
        "device_id",
        "user_id",
        "author_id",
    }
)

_RECIPIENT_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_WEEK_RECORD_RE = re.compile(r"^(\d{4}-W\d{2})\.json$")


class WebDataError(ValueError):
    """Named UI/API failure."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def project_root_from_config(config_path: Optional[Path] = None) -> Path:
    path = Path(config_path) if config_path is not None else DEFAULT_CONFIG_PATH
    return path.resolve().parent.parent


def config_path_for(root: Path) -> Path:
    return root / "config" / "pipeline.yaml"


def _read_json(path: Path) -> Optional[dict[str, Any]]:
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise WebDataError(f"invalid_json_object:{path.name}")
    return payload


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def load_cfg(root: Path) -> PipelineConfig:
    return load_config(config_path_for(root))


def current_week(root: Path, pulse: Optional[Mapping[str, Any]] = None) -> Optional[str]:
    data = pulse if pulse is not None else _read_json(root / "data" / "out" / PULSE_JSON_FILENAME)
    if not data or not data.get("window_end"):
        return None
    try:
        return iso_week_key(date.fromisoformat(str(data["window_end"])))
    except ValueError:
        return None


def _public_quote(quote: Mapping[str, Any]) -> dict[str, Any]:
    return {"theme": quote.get("theme"), "text": quote.get("text")}


def public_pulse_payload(pulse: Mapping[str, Any], *, week: Optional[str] = None) -> dict[str, Any]:
    """Stakeholder-safe pulse: no source_id, no delivery ids."""
    quotes = [_public_quote(item) for item in pulse.get("quotes") or []]
    return {
        "week": week,
        "window_start": pulse.get("window_start"),
        "window_end": pulse.get("window_end"),
        "review_count": pulse.get("review_count"),
        "summary": pulse.get("summary"),
        "themes": list(pulse.get("themes") or []),
        "theme_insights": dict(pulse.get("theme_insights") or {}),
        "quotes": quotes,
        "actions": [
            {
                "theme": item.get("theme"),
                "text": item.get("text"),
                "evidence_count": item.get("evidence_count"),
            }
            for item in pulse.get("actions") or []
        ],
        "word_count": pulse.get("word_count"),
    }


def _review_lookup(root: Path) -> dict[str, dict[str, Any]]:
    themed = _read_json(root / "data" / "processed" / THEMED_FILENAME) or {}
    lookup: dict[str, dict[str, Any]] = {}
    for item in themed.get("reviews") or []:
        if isinstance(item, dict) and item.get("id"):
            lookup[str(item["id"])] = {
                "id": item.get("id"),
                "rating": item.get("rating"),
                "title": item.get("title"),
                "text": item.get("text"),
                "date": item.get("date"),
                "theme": item.get("theme"),
            }
    return lookup


def operator_pulse_payload(root: Path) -> Optional[dict[str, Any]]:
    pulse = _read_json(root / "data" / "out" / PULSE_JSON_FILENAME)
    if pulse is None:
        return None
    week = current_week(root, pulse)
    lookup = _review_lookup(root)
    quotes = []
    for item in pulse.get("quotes") or []:
        source_id = str(item.get("source_id") or "")
        source = lookup.get(source_id)
        quotes.append(
            {
                "theme": item.get("theme"),
                "text": item.get("text"),
                "source_id": source_id,
                "source_review": source,
            }
        )
    payload = dict(pulse)
    payload["week"] = week
    payload["quotes"] = quotes
    payload["note_markdown"] = _read_text(root / "data" / "out" / PULSE_MD_FILENAME)
    payload["note_text"] = _read_text(root / "data" / "out" / PULSE_TXT_FILENAME)
    themed = _read_json(root / "data" / "processed" / THEMED_FILENAME) or {}
    payload["themed_count"] = themed.get("themed_count")
    payload["unthemed_count"] = themed.get("unthemed_count")
    return payload


def _read_text(path: Path) -> Optional[str]:
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def load_clusters(root: Path) -> Optional[dict[str, Any]]:
    return _read_json(root / "data" / "processed" / CLUSTERS_FILENAME)


def load_window_meta(root: Path) -> dict[str, Any]:
    windowed = _read_json(root / "data" / "processed" / WINDOWED_FILENAME) or {}
    themed = _read_json(root / "data" / "processed" / THEMED_FILENAME) or {}
    redacted = _read_json(root / "data" / "processed" / REDACTED_FILENAME) or {}
    return {
        "window_start": windowed.get("window_start"),
        "window_end": windowed.get("window_end"),
        "window_weeks": windowed.get("window_weeks"),
        "skipped_rows": windowed.get("skipped_rows"),
        "outside_window_count": windowed.get("outside_window_count"),
        "duplicate_count": windowed.get("duplicate_count"),
        "short_export": windowed.get("short_export"),
        "earliest_kept": windowed.get("earliest_kept"),
        "latest_kept": windowed.get("latest_kept"),
        "skip_reasons": windowed.get("skip_reasons") or {},
        "windowed_count": len(windowed.get("reviews") or []),
        "redacted_count": len(redacted.get("reviews") or []),
        "themed_count": themed.get("themed_count"),
        "unthemed_count": themed.get("unthemed_count"),
        "input_count": themed.get("input_count") or windowed.get("input_count"),
    }


def list_run_records(root: Path) -> list[dict[str, Any]]:
    runs_dir = root / "data" / "runs"
    if not runs_dir.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(runs_dir.iterdir(), reverse=True):
        match = _WEEK_RECORD_RE.match(path.name)
        if not match:
            continue
        payload = _read_json(path)
        if payload:
            records.append(payload)
    records.sort(key=lambda item: str(item.get("week") or ""), reverse=True)
    return records


def history_payload(root: Path) -> dict[str, Any]:
    records = list_run_records(root)
    comparison = None
    if len(records) >= 2:
        current, previous = records[0], records[1]
        current_counts = current.get("theme_counts") or {}
        previous_counts = previous.get("theme_counts") or {}
        themes = sorted(set(current_counts) | set(previous_counts) | set(CODEBOOK))
        comparison = {
            "current_week": current.get("week"),
            "previous_week": previous.get("week"),
            "themes": [
                {
                    "theme": theme,
                    "current": int(current_counts.get(theme, 0) or 0),
                    "previous": int(previous_counts.get(theme, 0) or 0),
                    "delta": int(current_counts.get(theme, 0) or 0)
                    - int(previous_counts.get(theme, 0) or 0),
                }
                for theme in themes
            ],
        }
    return {"weeks": records, "comparison": comparison}


def _safe_review(item: Mapping[str, Any]) -> dict[str, Any]:
    cleaned = {
        "id": item.get("id"),
        "rating": item.get("rating"),
        "title": item.get("title"),
        "text": item.get("text"),
        "date": item.get("date"),
        "theme": item.get("theme"),
    }
    for key in IDENTITY_KEYS:
        cleaned.pop(key, None)
    return cleaned


def list_reviews(
    root: Path,
    *,
    theme: Optional[str] = None,
    rating: Optional[int] = None,
    query: Optional[str] = None,
    page: int = 1,
    page_size: int = REVIEW_PAGE_SIZE,
) -> dict[str, Any]:
    themed = _read_json(root / "data" / "processed" / THEMED_FILENAME)
    if themed is None:
        return {"reviews": [], "total": 0, "page": 1, "page_size": page_size, "pages": 0}
    rows = [_safe_review(item) for item in themed.get("reviews") or [] if isinstance(item, dict)]
    if theme:
        wanted = theme.strip()
        rows = [row for row in rows if str(row.get("theme") or "") == wanted]
    if rating is not None:
        rows = [row for row in rows if int(row.get("rating") or 0) == rating]
    if query:
        needle = query.strip().lower()
        if needle:
            rows = [
                row
                for row in rows
                if needle in str(row.get("text") or "").lower()
                or needle in str(row.get("title") or "").lower()
            ]
    rows.sort(key=lambda row: str(row.get("date") or ""), reverse=True)
    page_size = max(1, min(page_size, 100))
    total = len(rows)
    pages = (total + page_size - 1) // page_size if total else 0
    page = max(1, page)
    if pages and page > pages:
        page = pages
    start = (page - 1) * page_size
    return {
        "reviews": rows[start : start + page_size],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "themes": list(CODEBOOK) + [UNTHEMED],
    }


def gate_payload(root: Path) -> dict[str, Any]:
    cfg = load_cfg(root)
    pulse_raw = _read_json(root / "data" / "out" / PULSE_JSON_FILENAME)
    note = _read_text(root / "data" / "out" / PULSE_TXT_FILENAME)
    themed = _read_json(root / "data" / "processed" / THEMED_FILENAME)
    week = current_week(root, pulse_raw) if pulse_raw else None
    record = load_run_record(root, week) if week else None
    live = None
    if pulse_raw and note and themed:
        reviews = [Review.from_dict(item) for item in themed.get("reviews") or []]
        pulse = Pulse.from_dict(pulse_raw)
        live = validate(note, pulse, reviews, config=cfg).to_dict()
    word_count = (pulse_raw or {}).get("word_count")
    checklist = [
        {
            "id": "themes",
            "label": "Top 3 themes from at most 5 clustered themes",
            "passed": bool(pulse_raw) and len((pulse_raw or {}).get("themes") or []) == cfg.pulse_theme_count,
        },
        {
            "id": "quotes",
            "label": "Exactly 3 verbatim quotes",
            "passed": bool(pulse_raw) and len((pulse_raw or {}).get("quotes") or []) == cfg.quote_count,
        },
        {
            "id": "actions",
            "label": "Exactly 3 grounded actions",
            "passed": bool(pulse_raw) and len((pulse_raw or {}).get("actions") or []) == cfg.action_count,
        },
        {
            "id": "length",
            "label": f"Note is at most {cfg.max_words} words",
            "passed": isinstance(word_count, int) and word_count <= cfg.max_words,
        },
        {
            "id": "privacy",
            "label": "Stakeholder note has no source_id",
            "passed": bool(note) and "source_id" not in (note or ""),
        },
    ]
    acceptance = None
    if week:
        acceptance = _read_json(root / "data" / "runs" / f"{week}.acceptance.json")
    return {
        "week": week,
        "run_record": record.to_dict() if record else None,
        "live_gate": live,
        "checklist": checklist,
        "word_count": word_count,
        "max_words": cfg.max_words,
        "acceptance": acceptance,
        "quality": quality_payload(root, week),
        "review_desk": review_desk_payload(root, pulse_raw, note, themed, record, cfg, week),
        "next_step": quality_next_step(
            quality_payload(root, week),
            live,
            record.to_dict() if record else None,
        ),
    }


def _theme_peer_reviews(
    themed: Optional[Mapping[str, Any]],
    theme: str,
    exclude_id: str,
    *,
    limit: int = 3,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in (themed or {}).get("reviews") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("theme") or "") != theme:
            continue
        if str(item.get("id") or "") == exclude_id:
            continue
        rows.append(_safe_review(item))
    rows.sort(key=lambda row: (int(row.get("rating") or 5), str(row.get("date") or "")))
    return rows[:limit]


def review_desk_payload(
    root: Path,
    pulse_raw: Optional[Mapping[str, Any]],
    note: Optional[str],
    themed: Optional[Mapping[str, Any]],
    record: Optional[Any],
    cfg: PipelineConfig,
    week: Optional[str],
) -> dict[str, Any]:
    """Evidence the operator needs to score quality without leaving Gate."""
    lookup = _review_lookup(root)
    quotes = []
    for item in (pulse_raw or {}).get("quotes") or []:
        if not isinstance(item, dict):
            continue
        source_id = str(item.get("source_id") or "")
        theme = str(item.get("theme") or "")
        quotes.append(
            {
                "theme": theme,
                "text": item.get("text"),
                "source_id": source_id,
                "source_review": lookup.get(source_id),
                "peer_reviews": _theme_peer_reviews(themed, theme, source_id),
            }
        )
    actions = []
    for item in (pulse_raw or {}).get("actions") or []:
        if not isinstance(item, dict):
            continue
        theme = str(item.get("theme") or "")
        actions.append(
            {
                "theme": theme,
                "text": item.get("text"),
                "evidence_count": item.get("evidence_count"),
                "source": item.get("source"),
                "owner": OWNER_BY_THEME.get(theme),
            }
        )
    draft = _read_json(root / "data" / "runs" / f"{week}.draft.json") if week else None
    return {
        "quotes": quotes,
        "actions": actions,
        "themes": list((pulse_raw or {}).get("themes") or []),
        "summary": (pulse_raw or {}).get("summary"),
        "note_text": note,
        "doc_url": getattr(record, "doc_url", None) if record else None,
        "doc_id": getattr(record, "doc_id", None) if record else None,
        "draft_id": (getattr(record, "draft_id", None) if record else None)
        or ((draft or {}).get("draft_id") if isinstance(draft, dict) else None),
        "recipient": cfg.recipient,
        "doc_title": cfg.doc_title_template.format(week=week) if week else cfg.doc_title_template,
        "email_subject": cfg.email_subject_template.format(week=week)
        if week
        else cfg.email_subject_template,
        "draft_to": (draft or {}).get("to") if isinstance(draft, dict) else None,
        "draft_subject": (draft or {}).get("subject") if isinstance(draft, dict) else None,
    }


def quality_path(root: Path, week: str) -> Path:
    return root / "data" / "runs" / f"{week}.quality.json"


_QUALITY_FIT = frozenset({"fit", "pass"})
_QUALITY_FAIL = frozenset({"unfit", "fail"})
_QUAL_EVALS = ("EV-QUAL-01", "EV-QUAL-02", "EV-QUAL-03", "EV-QUAL-04")
_DEL_EVALS = ("EV-DEL-03", "EV-DEL-04")


def quality_next_step(
    quality: Mapping[str, Any],
    live_gate: Optional[Mapping[str, Any]],
    record: Optional[Mapping[str, Any]],
) -> dict[str, Any]:
    """Tell the operator the next console step after the human quality desk."""
    results = {
        str(item.get("eval")): str(item.get("result") or "pending")
        for item in quality.get("items") or []
        if isinstance(item, dict)
    }
    failed_qual = [eval_id for eval_id in _QUAL_EVALS if results.get(eval_id) in _QUALITY_FAIL]
    pending_qual = [
        eval_id
        for eval_id in _QUAL_EVALS
        if results.get(eval_id, "pending") not in _QUALITY_FIT | _QUALITY_FAIL
    ]
    failed_del = [eval_id for eval_id in _DEL_EVALS if results.get(eval_id) in _QUALITY_FAIL]
    pending_del = [
        eval_id
        for eval_id in _DEL_EVALS
        if results.get(eval_id, "pending") not in _QUALITY_FIT | _QUALITY_FAIL
    ]
    if live_gate and live_gate.get("passed") is False:
        return {
            "code": "rerun_pipeline",
            "title": "Live gate failed",
            "detail": (
                "Rerun themes, review quoting, and classification from This week. "
                "Reuse the inbox export, or uncheck skip-fetch for a fresh pull."
            ),
            "rerun": True,
        }
    if failed_qual:
        return {
            "code": "rerun_classification",
            "title": "Quality check did not fit",
            "detail": (
                f"{', '.join(failed_qual)} did not fit. Rerun themes, reviews, and "
                "classification so each quote and action stays tied to that theme's reviews."
            ),
            "rerun": True,
            "failed": failed_qual,
        }
    if pending_qual:
        return {
            "code": "finish_quality",
            "title": "Finish the human quality desk",
            "detail": "Score every QUAL eval from the evidence on this page, then save.",
            "rerun": False,
        }
    doc_ready = bool(record and (record.get("doc_url") or record.get("doc_id")))
    draft_ready = bool(record and record.get("draft_id"))
    if not doc_ready or not draft_ready:
        return {
            "code": "deliver",
            "title": "Quality fits",
            "detail": (
                "Prepare delivery, publish the Doc, and create an unsent Gmail draft. "
                "Then score EV-DEL-03 and EV-DEL-04."
            ),
            "rerun": False,
        }
    if "EV-DEL-03" in failed_del:
        return {
            "code": "republish_doc",
            "title": "Doc check did not fit",
            "detail": "Publish the Doc again so it matches pulse.txt, then rescore EV-DEL-03.",
            "rerun": False,
        }
    if "EV-DEL-04" in failed_del:
        return {
            "code": "recreate_draft",
            "title": "Draft check did not fit",
            "detail": (
                "Create a new unsent Gmail draft to the recorded recipient and subject, "
                "confirm it is still in Drafts, then rescore EV-DEL-04. Mail is never sent."
            ),
            "rerun": False,
        }
    if pending_del:
        return {
            "code": "score_delivery",
            "title": "Score the Doc and draft",
            "detail": "Open the Doc and the Gmail draft, then save EV-DEL-03 and EV-DEL-04.",
            "rerun": False,
        }
    return {
        "code": "accepted",
        "title": "Human checks fit",
        "detail": "Quality and delivery scores are fit. This week can be accepted.",
        "rerun": False,
    }


def quality_payload(root: Path, week: Optional[str]) -> dict[str, Any]:
    items = []
    stored: dict[str, Any] = {}
    if week:
        stored = _read_json(quality_path(root, week)) or {}
        acceptance = _read_json(root / "data" / "runs" / f"{week}.acceptance.json") or {}
        for entry in acceptance.get("human_pending") or []:
            if isinstance(entry, dict) and entry.get("eval"):
                stored.setdefault("items", {})
                stored["items"].setdefault(entry["eval"], entry.get("result") or "pending")
    saved = stored.get("items") or {}
    for eval_id, text in HUMAN_ITEMS:
        items.append(
            {
                "eval": eval_id,
                "item": text,
                "result": saved.get(eval_id, "pending"),
            }
        )
    return {"week": week, "items": items, "updated_at": stored.get("updated_at")}


def save_quality(root: Path, results: Mapping[str, Any]) -> dict[str, Any]:
    pulse = _read_json(root / "data" / "out" / PULSE_JSON_FILENAME)
    week = current_week(root, pulse)
    if not week:
        raise WebDataError("quality:no_current_week")
    items: dict[str, str] = {}
    known = {eval_id for eval_id, _ in HUMAN_ITEMS}
    for eval_id, value in results.items():
        if eval_id not in known:
            raise WebDataError(f"quality:unknown_eval:{eval_id}")
        result = str(value).strip().lower()
        if result not in QUALITY_RESULTS:
            raise WebDataError(f"quality:invalid_result:{eval_id}")
        items[eval_id] = result
    existing = quality_payload(root, week)
    merged = {entry["eval"]: entry["result"] for entry in existing["items"]}
    merged.update(items)
    payload = {"week": week, "items": merged, "updated_at": _utc_now_iso()}
    path = quality_path(root, week)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    saved = quality_payload(root, week)
    gate = gate_payload(root)
    saved["saved"] = True
    saved["next_step"] = gate.get("next_step")
    return saved


WORKFLOW_STEPS = (
    ("run", "Run"),
    ("score", "Score note"),
    ("doc", "Create Doc"),
    ("draft", "Create draft"),
    ("final", "Final check"),
    ("accepted", "Accepted"),
)


def _parse_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _next(
    title: str,
    detail: str,
    view: Optional[str],
    *,
    label: Optional[str] = None,
    rerun: bool = False,
) -> dict[str, Any]:
    return {"title": title, "detail": detail, "view": view, "label": label, "rerun": rerun}


def workflow_payload(root: Path, run_state: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """One answer to "which step is this week on, and what do I do next?" for every tab."""
    pulse = _read_json(root / "data" / "out" / PULSE_JSON_FILENAME)
    week = current_week(root, pulse) if pulse else None
    record = load_run_record(root, week) if week else None
    rec = record.to_dict() if record else {}
    run = dict(run_state or {})
    quality = quality_payload(root, week)
    results = {item["eval"]: item["result"] for item in quality["items"]}
    last_step = rec.get("last_step")

    # A deliver-mode run whose gate passed but whose prepare step failed is a delivery problem, not a run problem.
    run_failed = run.get("status") == "fail" and run.get("gate_result") != "pass"
    running = run.get("status") == "running"
    gate_passed = bool(pulse) and rec.get("gate_result") == "pass" and not run_failed and not running
    qual_failed = [eval_id for eval_id in _QUAL_EVALS if results.get(eval_id) in _QUALITY_FAIL]
    qual_fit = all(results.get(eval_id) in _QUALITY_FIT for eval_id in _QUAL_EVALS)
    doc_done = last_step in {STEP_DOCS_DONE, STEP_GMAIL_FAILED, STEP_COMPLETE} and bool(rec.get("doc_url"))
    draft_done = last_step == STEP_COMPLETE and bool(rec.get("draft_id"))
    # A final score only counts when it was saved after the current draft was recorded.
    scored_at = _parse_iso(quality.get("updated_at"))
    drafted_at = _parse_iso(rec.get("finished_at"))
    final_scores_current = bool(draft_done and scored_at and (drafted_at is None or scored_at >= drafted_at))
    final = {
        eval_id: (results.get(eval_id, "pending") if final_scores_current else "pending")
        for eval_id in _DEL_EVALS
    }
    final_failed = [eval_id for eval_id, value in final.items() if value in _QUALITY_FAIL]
    final_fit = all(value in _QUALITY_FIT for value in final.values())

    done = {
        "run": gate_passed,
        "score": gate_passed and qual_fit,
        "doc": doc_done,
        "draft": draft_done,
        "final": draft_done and final_fit,
        "accepted": gate_passed and qual_fit and draft_done and final_fit,
    }
    current = next((step_id for step_id, _ in WORKFLOW_STEPS if not done[step_id]), "accepted")
    failed_here = False

    if current == "run":
        if running:
            step = _next("A run is in progress", "Keep this page open until the run finishes.", None)
        elif run_failed:
            failed_here = True
            step = _next(
                "The last run failed",
                f"{run.get('message') or 'The run stopped.'} Fix the cause, then start the run again on This week.",
                "week",
                label="Go to This week",
            )
        elif pulse and rec.get("gate_result") == "fail":
            failed_here = True
            step = _next(
                "The gate failed",
                "The note did not pass its checks. Start a new run on This week.",
                "week",
                label="Go to This week",
            )
        else:
            step = _next(
                "Build this week's note",
                "Start a run on This week. Either mode works; neither one creates the Doc or the draft.",
                "week",
                label="Go to This week",
            )
    elif current == "score":
        if qual_failed:
            failed_here = True
            step = _next(
                "A note check did not fit",
                f"{', '.join(qual_failed)} did not fit. Rerun themes and classification, then score the new note.",
                "gate",
                label="Go to Gate",
                rerun=True,
            )
        else:
            step = _next(
                "Score the note",
                "On the Gate tab, score EV-QUAL-01 to EV-QUAL-04 from the evidence, then save.",
                "gate",
                label="Go to Gate",
            )
    elif current == "doc":
        payload = _read_json(root / "data" / "out" / DELIVERY_FILENAME) or {}
        docs = payload.get("docs") if isinstance(payload.get("docs"), dict) else {}
        if last_step == STEP_DOCS_PENDING:
            action = docs.get("action") or ("update" if rec.get("doc_id") else "create")
            verb = "Update the existing Google Doc" if action == "update" else "Create the Google Doc"
            job = load_job(root)
            if job_is_active(job, week) and job and job.get("action") == "create_doc":
                step = _next(
                    verb,
                    "The delivery worker is creating the Doc. Keep this page open. "
                    "When the Doc link appears, open it and check it matches the note.",
                    "delivery",
                    label="Go to Delivery",
                )
            else:
                step = _next(
                    verb,
                    "Click Create Doc on the Delivery tab. After the Doc link appears, "
                    "open it and check it matches the note.",
                    "delivery",
                    label="Go to Delivery",
                )
        elif last_step == STEP_DOCS_FAILED:
            failed_here = True
            step = _next(
                "The last Doc attempt failed",
                "Click Prepare delivery on the Delivery tab to try the Doc again.",
                "delivery",
                label="Go to Delivery",
            )
        else:
            step = _next(
                "Prepare delivery",
                "Click Prepare delivery on the Delivery tab. It writes the instructions for the Doc and the draft.",
                "delivery",
                label="Go to Delivery",
            )
    elif current == "draft":
        if last_step == STEP_GMAIL_FAILED:
            failed_here = True
            step = _next(
                "The last draft attempt failed",
                "Click Prepare delivery on the Delivery tab. It keeps the Doc and asks only for a new draft.",
                "delivery",
                label="Go to Delivery",
            )
        else:
            job = load_job(root)
            if job_is_active(job, week) and job and job.get("action") == "create_draft":
                step = _next(
                    "Create the unsent Gmail draft",
                    "The delivery worker is creating the draft. Mail is never sent. "
                    "When the draft id appears, open Gmail and confirm it is still in Drafts.",
                    "delivery",
                    label="Go to Delivery",
                )
            else:
                step = _next(
                    "Create the unsent Gmail draft",
                    "Open the Doc and check it. Then click Create draft on the Delivery tab. "
                    "Mail is never sent. After the draft id appears, confirm it is still in Drafts.",
                    "delivery",
                    label="Go to Delivery",
                )
    elif current == "final":
        if final_failed:
            failed_here = True
            what = "The Doc did not match the note" if "EV-DEL-03" in final_failed else "The draft was not right"
            step = _next(
                what,
                "Click Prepare delivery to update the same Doc, record it, create a new unsent draft, "
                "record it, then score Final check again.",
                "delivery",
                label="Go to Delivery",
            )
        else:
            step = _next(
                "Check the Doc and the draft",
                "Open the Doc and the Gmail draft, then score EV-DEL-03 and EV-DEL-04 on Final check.",
                "final",
                label="Go to Final check",
            )
    else:
        step = _next("This week is accepted", "The note, the Doc, and the draft all fit. Mail is never sent.", None)

    current_index = [step_id for step_id, _ in WORKFLOW_STEPS].index(current)
    steps = []
    for index, (step_id, label) in enumerate(WORKFLOW_STEPS):
        if step_id == current and current != "accepted":
            status = "failed" if failed_here else "current"
        elif index < current_index or current == "accepted":
            status = "done"
        else:
            status = "todo"
        steps.append({"id": step_id, "label": label, "status": status})
    return {
        "week": week,
        "current": current,
        "steps": steps,
        "next": step,
        "final_unlocked": draft_done,
        "final_scores_current": final_scores_current,
        "redo_delivery": current == "final" and failed_here,
    }


def _llm_key_present(cfg: PipelineConfig, root: Path) -> bool:
    name = cfg.llm.api_key_env
    if os.environ.get(name, "").strip():
        return True
    env_path = root / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and key.strip().removeprefix("export ").strip() == name and value.strip():
                return True
    return False


def config_payload(root: Path) -> dict[str, Any]:
    cfg = load_cfg(root)
    return {
        "editable": {
            "window_weeks": cfg.window_weeks,
            "recipient": cfg.recipient,
            "default_run_mode": cfg.default_run_mode,
            "llm_enabled": cfg.llm.enabled,
        },
        "readonly": {
            "package_id": cfg.package_id,
            "max_themes": cfg.max_themes,
            "pulse_theme_count": cfg.pulse_theme_count,
            "quote_count": cfg.quote_count,
            "action_count": cfg.action_count,
            "max_words": cfg.max_words,
            "export_path": "data/inbox/",
            "locale": cfg.locale,
            "country": cfg.country,
            "fetch_count": cfg.fetch_count,
            "allow_short_export": cfg.allow_short_export,
            "allow_short_corpus": cfg.allow_short_corpus,
            "doc_title_template": cfg.doc_title_template,
            "email_subject_template": cfg.email_subject_template,
            "columns": dict(cfg.columns),
            "identity_columns": list(cfg.identity_columns),
            "llm": {
                "base_url": cfg.llm.base_url,
                "model": cfg.llm.model,
                "api_key_env": cfg.llm.api_key_env,
                "api_key_present": _llm_key_present(cfg, root),
                "reasoning_effort": cfg.llm.reasoning_effort,
                "sample_reviews_per_theme": cfg.llm.sample_reviews_per_theme,
                "max_summary_words": cfg.llm.max_summary_words,
                "max_insight_words": cfg.llm.max_insight_words,
                "max_action_words": cfg.llm.max_action_words,
                "timeout_seconds": cfg.llm.timeout_seconds,
            },
        },
        "bounds": {
            "window_weeks": [MIN_WINDOW_WEEKS, MAX_WINDOW_WEEKS],
            "run_modes": sorted(ALLOWED_RUN_MODES),
        },
    }


def _yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    text = str(value)
    if text == "" or any(ch in text for ch in ":#{}[]&*!|>'\"%`"):
        return json.dumps(text)
    return text


def _replace_top_level(text: str, key: str, value: Any) -> str:
    pattern = re.compile(rf"^({re.escape(key)}:\s*).*$", re.MULTILINE)
    replacement = rf"\g<1>{_yaml_scalar(value)}"
    updated, count = pattern.subn(replacement, text, count=1)
    if count != 1:
        raise WebDataError(f"config:missing_key:{key}")
    return updated


def _replace_llm_enabled(text: str, enabled: bool) -> str:
    lines = text.splitlines(keepends=True)
    in_llm = False
    replaced = False
    for index, line in enumerate(lines):
        stripped = line.lstrip()
        if re.match(r"^llm:\s*$", line):
            in_llm = True
            continue
        if in_llm and line and not line.startswith((" ", "\t")) and not stripped.startswith("#"):
            break
        if in_llm and re.match(r"^[ \t]+enabled:\s*", line):
            indent = re.match(r"^([ \t]+)", line).group(1)
            newline = "\n" if line.endswith("\n") else ""
            lines[index] = f"{indent}enabled: {_yaml_scalar(enabled)}{newline}"
            replaced = True
            break
    if not replaced:
        raise WebDataError("config:missing_key:llm.enabled")
    return "".join(lines)


def save_editable_config(root: Path, updates: Mapping[str, Any]) -> dict[str, Any]:
    unknown = [key for key in updates if key not in {"window_weeks", "recipient", "default_run_mode", "llm_enabled"}]
    if unknown:
        raise WebDataError(f"config:readonly_or_unknown:{','.join(unknown)}")
    path = config_path_for(root)
    if not path.is_file():
        raise WebDataError("config_file_missing")
    original = path.read_text(encoding="utf-8")
    text = original
    if "window_weeks" in updates:
        try:
            weeks = int(updates["window_weeks"])
        except (TypeError, ValueError) as exc:
            raise WebDataError("window_weeks_missing_or_invalid") from exc
        if weeks < MIN_WINDOW_WEEKS or weeks > MAX_WINDOW_WEEKS:
            raise WebDataError(
                f"window_weeks_out_of_range:{weeks}_allowed_{MIN_WINDOW_WEEKS}_to_{MAX_WINDOW_WEEKS}"
            )
        text = _replace_top_level(text, "window_weeks", weeks)
    if "recipient" in updates:
        recipient = str(updates["recipient"]).strip()
        if not recipient or not _RECIPIENT_RE.match(recipient):
            raise WebDataError("recipient_missing_or_invalid")
        text = _replace_top_level(text, "recipient", recipient)
    if "default_run_mode" in updates:
        mode = str(updates["default_run_mode"]).strip().lower()
        if mode not in ALLOWED_RUN_MODES:
            raise WebDataError(f"default_run_mode_unknown:{mode}")
        text = _replace_top_level(text, "default_run_mode", mode)
    if "llm_enabled" in updates:
        enabled = updates["llm_enabled"]
        if not isinstance(enabled, bool):
            raise WebDataError("llm.enabled_missing_or_invalid")
        text = _replace_llm_enabled(text, enabled)

    raw = yaml.safe_load(text)
    if not isinstance(raw, dict):
        raise WebDataError("config_missing_or_invalid")
    try:
        validate_raw_config(raw, project_root=root)
    except ConfigError as exc:
        raise WebDataError(exc.reason) from exc
    path.write_text(text, encoding="utf-8")
    return config_payload(root)


def delivery_actions(
    gate_ready: bool,
    last_step: Optional[str],
    *,
    redo_delivery: bool = False,
    accepted: bool = False,
    scores_fit: bool = True,
    job_active: bool = False,
) -> dict[str, dict[str, Any]]:
    """Delivery buttons the weekly flow needs now; the rest are disabled with a plain reason."""
    names = (
        "prepare",
        "create_doc",
        "create_draft",
        "record_doc",
        "record_doc_failed",
        "record_draft",
        "record_draft_failed",
    )
    if not gate_ready:
        blocked = "The note has not passed the gate yet. Start a run on This week first."
        return {name: {"enabled": False, "reason": blocked, "primary": False} for name in names}
    if last_step == STEP_COMPLETE:
        if redo_delivery:
            complete = "Final check found a problem. Click Prepare delivery to update the Doc and create a new draft."
        elif accepted:
            complete = "This week is accepted. Prepare delivery opens again after a new run."
        else:
            complete = "Delivery is complete: the Doc and the draft are recorded. Next, score them on the Final check tab."
    else:
        complete = ""
    prepare_ok = last_step not in {STEP_DOCS_PENDING, STEP_DOCS_DONE, STEP_COMPLETE} or (
        last_step == STEP_COMPLETE and redo_delivery
    )
    if last_step == STEP_DOCS_PENDING:
        prepare_reason = "Delivery is already prepared. Next, click Create Doc."
    elif last_step == STEP_DOCS_DONE:
        prepare_reason = "Delivery is already prepared and the Doc is recorded. Next, click Create draft."
    else:
        prepare_reason = complete
    if last_step == STEP_DOCS_FAILED:
        not_pending = "The last Doc attempt was marked failed. Click Prepare delivery first."
    elif last_step == STEP_GMAIL_FAILED:
        not_pending = "The Doc is already recorded. Click Prepare delivery to retry only the draft."
    elif last_step == STEP_DOCS_DONE:
        not_pending = "The Doc is already recorded. Next, create the draft and record it."
    elif last_step == STEP_COMPLETE:
        not_pending = complete
    else:
        not_pending = "Click Prepare delivery first."
    if last_step == STEP_DOCS_PENDING:
        no_doc = "Record the Doc first."
    elif last_step == STEP_COMPLETE:
        no_doc = complete
    else:
        no_doc = not_pending
    docs_ok = last_step == STEP_DOCS_PENDING
    draft_ok = last_step == STEP_DOCS_DONE
    create_doc_ok = docs_ok and scores_fit and not job_active
    create_draft_ok = draft_ok and not job_active
    if job_active:
        busy = "The delivery worker is working on this step. Wait for it to finish."
        docs_ok = False
        draft_ok = False
        not_pending = busy
        no_doc = busy
        prepare_ok = False
        prepare_reason = busy
    if not scores_fit and last_step == STEP_DOCS_PENDING:
        create_doc_reason = "Score the note on the Gate tab first."
    elif job_active:
        create_doc_reason = "The delivery worker is working on this step. Wait for it to finish."
    elif last_step == STEP_DOCS_PENDING:
        create_doc_reason = None
    else:
        create_doc_reason = not_pending if last_step != STEP_DOCS_PENDING else "Click Prepare delivery first."
    if job_active:
        create_draft_reason = "The delivery worker is working on this step. Wait for it to finish."
    elif last_step == STEP_DOCS_DONE:
        create_draft_reason = None
    else:
        create_draft_reason = no_doc
    return {
        "prepare": {"enabled": prepare_ok, "reason": None if prepare_ok else prepare_reason, "primary": prepare_ok},
        "create_doc": {
            "enabled": create_doc_ok,
            "reason": None if create_doc_ok else create_doc_reason,
            "primary": create_doc_ok,
        },
        "create_draft": {
            "enabled": create_draft_ok,
            "reason": None if create_draft_ok else create_draft_reason,
            "primary": create_draft_ok,
        },
        "record_doc": {"enabled": docs_ok, "reason": None if docs_ok else not_pending, "primary": False},
        "record_doc_failed": {"enabled": docs_ok, "reason": None if docs_ok else not_pending, "primary": False},
        "record_draft": {"enabled": draft_ok, "reason": None if draft_ok else no_doc, "primary": False},
        "record_draft_failed": {"enabled": draft_ok, "reason": None if draft_ok else no_doc, "primary": False},
    }


def delivery_payload(root: Path) -> dict[str, Any]:
    cfg = load_cfg(root)
    pulse = _read_json(root / "data" / "out" / PULSE_JSON_FILENAME)
    week = current_week(root, pulse) if pulse else None
    record = load_run_record(root, week) if week else None
    payload_file = _read_json(root / "data" / "out" / DELIVERY_FILENAME)
    draft = None
    if week:
        draft = _read_json(root / "data" / "runs" / f"{week}.draft.json")
    ready = False
    refuse_reason = None
    if pulse:
        try:
            check_gate(root)
            ready = True
        except DeliverError as exc:
            refuse_reason = exc.reason
    inbox = root / "data" / "inbox" / "groww_reviews.csv"
    last_step = record.last_step if record else None
    flow = workflow_payload(root)
    job = load_job(root)
    if job and week and job.get("week") and job.get("week") != week:
        job = None
    note_scored = bool(week and scores_fit(root, week))
    return {
        "week": week,
        "gate_ready": ready,
        "refuse_reason": refuse_reason,
        "job": job,
        "actions": delivery_actions(
            ready,
            last_step,
            redo_delivery=flow["redo_delivery"],
            accepted=flow["current"] == "accepted",
            scores_fit=note_scored,
            job_active=job_is_active(job, week),
        ),
        "doc_is_current": last_step in {STEP_DOCS_DONE, STEP_GMAIL_FAILED, STEP_COMPLETE},
        "run_record": record.to_dict() if record else None,
        "payload": payload_file,
        "draft": {
            "draft_id": (draft or {}).get("draft_id"),
            "to": (draft or {}).get("to"),
            "subject": (draft or {}).get("subject"),
            "recorded_at": (draft or {}).get("recorded_at"),
        }
        if draft
        else None,
        "packaging": {
            "doc_title": cfg.doc_title_template.format(week=week) if week else cfg.doc_title_template,
            "email_subject": cfg.email_subject_template.format(week=week)
            if week
            else cfg.email_subject_template,
            "recipient": cfg.recipient,
        },
        "inbox_export_present": inbox.is_file(),
        "never_send": True,
    }


def overview_payload(root: Path, run_state: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    cfg = load_cfg(root)
    pulse = operator_pulse_payload(root)
    week = current_week(root, pulse) if pulse else None
    record = load_run_record(root, week) if week else None
    clusters = load_clusters(root)
    window = load_window_meta(root)
    inbox = root / "data" / "inbox" / "groww_reviews.csv"
    matched = None
    if pulse and pulse.get("themed_count") is not None:
        matched = pulse.get("themed_count")
    return {
        "week": week,
        "pulse_present": pulse is not None,
        "pulse": pulse,
        "run_record": record.to_dict() if record else None,
        "window": window,
        "matched_theme_count": matched,
        "clusters": clusters,
        "config_summary": {
            "window_weeks": cfg.window_weeks,
            "recipient": cfg.recipient,
            "default_run_mode": cfg.default_run_mode,
            "llm_enabled": cfg.llm.enabled,
            "max_words": cfg.max_words,
        },
        "inbox_export_present": inbox.is_file(),
        "run": dict(run_state or {"status": "idle"}),
        "stakeholder_path": "/pulse",
        "workflow": workflow_payload(root, run_state),
    }


def public_page_payload(root: Path) -> dict[str, Any]:
    pulse = _read_json(root / "data" / "out" / PULSE_JSON_FILENAME)
    if pulse is None:
        return {"ready": False, "pulse": None}
    week = current_week(root, pulse)
    themed = _read_json(root / "data" / "processed" / THEMED_FILENAME) or {}
    payload = public_pulse_payload(pulse, week=week)
    payload["themed_count"] = themed.get("themed_count")
    return {"ready": True, "pulse": payload}


DATA_DIR_NAMES = ("inbox", "processed", "out", "runs")

# Optional operator download after a gate pass. `run.json` is an alias for data/runs/{week}.json.
GATED_OUT_ARTIFACTS = (
    (PULSE_MD_FILENAME, "text/markdown; charset=utf-8"),
    (PULSE_TXT_FILENAME, "text/plain; charset=utf-8"),
    (PULSE_JSON_FILENAME, "application/json; charset=utf-8"),
    (DELIVERY_FILENAME, "application/json; charset=utf-8"),
)


def data_root(root: Path) -> Path:
    """Weekly store. On Railway this is /app/data when the volume is mounted there."""
    return root / "data"


def ensure_data_dirs(root: Path) -> None:
    """Create empty data directories so the first request after a wake does not fail."""
    store = data_root(root)
    for name in DATA_DIR_NAMES:
        (store / name).mkdir(parents=True, exist_ok=True)


def _gate_ready(root: Path) -> tuple[bool, Optional[str], Optional[str]]:
    pulse = _read_json(root / "data" / "out" / PULSE_JSON_FILENAME)
    week = current_week(root, pulse) if pulse else None
    try:
        check_gate(root)
        return True, week, None
    except DeliverError as exc:
        return False, week, exc.reason


def artifacts_payload(root: Path) -> dict[str, Any]:
    """List the gated files kept on the weekly store. Download is optional."""
    ready, week, refuse_reason = _gate_ready(root)
    files: list[dict[str, Any]] = []
    store = data_root(root)
    for name, content_type in GATED_OUT_ARTIFACTS:
        path = store / "out" / name
        files.append(
            {
                "name": name,
                "path": f"data/out/{name}",
                "present": path.is_file(),
                "content_type": content_type,
                "download": f"/api/artifacts/{name}",
            }
        )
    run_name = f"{week}.json" if week else "run.json"
    run_path = store / "runs" / run_name if week else None
    files.append(
        {
            "name": run_name,
            "path": f"data/runs/{run_name}" if week else "data/runs/{week}.json",
            "present": bool(run_path and run_path.is_file()),
            "content_type": "application/json; charset=utf-8",
            "download": "/api/artifacts/run.json",
        }
    )
    downloadable = ready and all(
        item["present"] for item in files if item["name"] != DELIVERY_FILENAME
    )
    return {
        "ready": ready,
        "week": week,
        "refuse_reason": refuse_reason,
        "files": files,
        "bundle": "/api/artifacts.zip" if downloadable else None,
        "store": "data",
        "session_only": False,
    }


def resolve_artifact(root: Path, name: str) -> tuple[Path, str, str]:
    """Return (path, download filename, content type) for an allowlisted artifact."""
    wanted = str(name or "").strip()
    if not wanted or "/" in wanted or "\\" in wanted or wanted in {".", ".."}:
        raise WebDataError("artifact_unknown")
    ready, week, refuse_reason = _gate_ready(root)
    if not ready:
        raise WebDataError(refuse_reason or "gate_not_passed")
    for filename, content_type in GATED_OUT_ARTIFACTS:
        if wanted == filename:
            path = data_root(root) / "out" / filename
            if not path.is_file():
                raise WebDataError(f"artifact_missing:{filename}")
            return path, filename, content_type
    if wanted in {"run.json", f"{week}.json"} and week:
        path = data_root(root) / "runs" / f"{week}.json"
        if not path.is_file():
            raise WebDataError(f"artifact_missing:{week}.json")
        return path, f"{week}.json", "application/json; charset=utf-8"
    raise WebDataError("artifact_unknown")


def gated_artifact_bundle(root: Path) -> tuple[bytes, str]:
    """Zip the gated download set. delivery.json is included when prepare has run."""
    import io
    import zipfile

    manifest = artifacts_payload(root)
    if not manifest["ready"] or not manifest["bundle"]:
        raise WebDataError(manifest.get("refuse_reason") or "artifacts_not_ready")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for item in manifest["files"]:
            if not item["present"]:
                continue
            lookup = "run.json" if str(item.get("download") or "").endswith("run.json") else item["name"]
            path, filename, _content_type = resolve_artifact(root, lookup)
            archive.write(path, arcname=filename)
    week = manifest.get("week") or "week"
    return buffer.getvalue(), f"groww-pulse-{week}.zip"
