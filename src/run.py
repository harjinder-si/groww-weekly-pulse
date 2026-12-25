"""
Operator CLI: fetch through validate (local), then the Phase 7 deliver hand-off.

Modes:
  local / --mode local / --no-deliver — gate only; never call Docs or Gmail
  deliver — after a gate pass, write data/out/delivery.json for the agent's
            Docs/Gmail MCP calls (see src/deliver.py). Python never calls Google.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

# Allow `python src/run.py ...` without an editable install (plan exit check).
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.compose import ComposeError, ComposeResult, compose, write_pulse_artifacts
from src.config import ALLOWED_RUN_MODES, PipelineConfig, load_config
from src.deliver import DeliverError, load_run_record, note_sha256
from src.deliver import prepare as prepare_delivery
from src.fetch import FetchError, FetchResult, fetch_reviews
from src.ingest import IngestError, IngestResult, ingest
from src.privacy import PrivacyError, PrivacyResult, redact
from src.records import Pulse, RunRecord
from src.themes import ThemesError, ThemesResult, classify_and_rank
from src.validate import GateResult, validate

# Forbidden for this module: Google Docs/Gmail HTTP clients (Phase 6 local scope).
_FORBIDDEN_GOOGLE_MODULES = frozenset(
    {
        "googleapiclient",
        "google.oauth2",
        "google.auth",
        "google_auth_oauthlib",
    }
)


class RunError(ValueError):
    """Raised when the weekly run stops with a named reason."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class RunResult:
    """Local (or deliver-stub) outcome for one weekly run."""

    mode: str
    gate: GateResult
    pulse: Optional[Pulse] = None
    note_text: Optional[str] = None
    week: Optional[str] = None
    run_record: Optional[RunRecord] = None
    run_record_path: Optional[Path] = None
    json_path: Optional[Path] = None
    txt_path: Optional[Path] = None
    delivered: bool = False
    delivery_reason: Optional[str] = None
    delivery_payload_path: Optional[Path] = None
    failed_stage: Optional[str] = None
    stage_reason: Optional[str] = None
    fetch: Optional[FetchResult] = None
    ingest: Optional[IngestResult] = None
    privacy: Optional[PrivacyResult] = None
    themes: Optional[ThemesResult] = None
    compose: Optional[ComposeResult] = None
    local_payload: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.gate.passed and self.failed_stage is None


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _out_dir(root: Path) -> Path:
    return root / "data" / "out"


def _runs_dir(root: Path) -> Path:
    return root / "data" / "runs"


def iso_week_key(value: date) -> str:
    """ISO week key used in run filenames and packaging templates."""
    iso = value.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def resolve_mode(
    *,
    cli_mode: Optional[str] = None,
    no_deliver: bool = False,
    config: PipelineConfig,
) -> str:
    """Resolve operator mode from CLI flags and config default."""
    if no_deliver:
        return "local"
    if cli_mode is not None:
        mode = cli_mode.strip().lower()
        if mode not in ALLOWED_RUN_MODES:
            raise RunError(f"run_mode_unknown:{mode}")
        return mode
    return config.default_run_mode


def _assert_no_google_http_client() -> None:
    """Local mode must not load a Google Docs/Gmail HTTP client."""
    loaded = sorted(
        name
        for name in sys.modules
        if any(name == banned or name.startswith(banned + ".") for banned in _FORBIDDEN_GOOGLE_MODULES)
    )
    if loaded:
        raise RunError(f"google_http_client_loaded:{','.join(loaded)}")


def write_run_record(
    record: RunRecord,
    *,
    project_root: Optional[Path] = None,
) -> Path:
    """Write data/runs/{week}.json.

    A same-week rerun keeps the doc id/url Docs returned earlier so the next
    deliver updates that document instead of creating a second one.
    """
    root = project_root or _project_root()
    directory = _runs_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{record.week}.json"
    if record.doc_id is None and path.is_file():
        try:
            previous = RunRecord.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, KeyError, TypeError):
            previous = None
        if previous is not None and previous.doc_id:
            record.doc_id = previous.doc_id
            record.doc_url = previous.doc_url
    with path.open("w", encoding="utf-8") as handle:
        json.dump(record.to_dict(), handle, indent=2)
        handle.write("\n")
    return path


def _theme_counts(themes: ThemesResult) -> dict[str, int]:
    return {cluster.theme: cluster.count for cluster in themes.clusters}


def _local_payload(pulse: Pulse, *, send: bool = False) -> dict[str, Any]:
    """Stakeholder-facing local payload; must never carry a send flag when local."""
    payload = {
        "note_ready": True,
        "word_count": pulse.word_count,
        "review_count": pulse.review_count,
        "doc_id": pulse.doc_id,
        "doc_url": pulse.doc_url,
        "draft_id": pulse.draft_id,
    }
    if send:
        payload["send"] = True
    return payload


def run_pipeline(
    *,
    config: Optional[PipelineConfig] = None,
    mode: Optional[str] = None,
    no_deliver: bool = False,
    project_root: Optional[Path] = None,
    export_file: Optional[Path] = None,
    skip_fetch: bool = False,
    run_date: Optional[date] = None,
    use_llm: Optional[bool] = None,
    llm_complete: Optional[Callable[..., Any]] = None,
    fetch_pull: Optional[Callable[..., list[dict[str, Any]]]] = None,
) -> RunResult:
    """
    Execute fetch → ingest → redact → themes → compose → gate.

    In local mode, stop after the gate. Never call Docs or Gmail.
    On gate failure, do not overwrite a previous good pulse.txt.
    """
    root = project_root or _project_root()
    cfg = config or load_config()
    resolved_mode = resolve_mode(cli_mode=mode, no_deliver=no_deliver, config=cfg)
    today = run_date or date.today()
    started_at = _utc_now_iso()

    _assert_no_google_http_client()

    fetch_result: Optional[FetchResult] = None
    ingest_result: Optional[IngestResult] = None
    privacy_result: Optional[PrivacyResult] = None
    themes_result: Optional[ThemesResult] = None
    compose_result: Optional[ComposeResult] = None

    def _apply_llm_audit(record: RunRecord) -> None:
        if compose_result is None:
            record.llm_used = False if use_llm is False else None
            return
        usage = compose_result.token_usage or {}
        record.llm_used = (
            compose_result.summary_source == "llm"
            or compose_result.insights_source == "llm"
            or compose_result.actions_status in {"llm", "partial"}
        )
        record.llm_prompt_tokens = usage.get("prompt_tokens")
        record.llm_completion_tokens = usage.get("completion_tokens")
        record.llm_total_tokens = usage.get("total_tokens")
        if record.llm_used is False and record.llm_total_tokens is None:
            record.llm_prompt_tokens = 0
            record.llm_completion_tokens = 0
            record.llm_total_tokens = 0

    def _fail_stage(stage: str, reason: str) -> RunResult:
        week = iso_week_key(today)
        record = RunRecord(
            week=week,
            mode=resolved_mode,
            gate_result="fail",
            started_at=started_at,
            finished_at=_utc_now_iso(),
            last_step=stage,
            failed_rules=[reason],
        )
        _apply_llm_audit(record)
        path = write_run_record(record, project_root=root)
        return RunResult(
            mode=resolved_mode,
            gate=GateResult(passed=False, failed_rules=[reason]),
            week=week,
            run_record=record,
            run_record_path=path,
            failed_stage=stage,
            stage_reason=reason,
            fetch=fetch_result,
            ingest=ingest_result,
            privacy=privacy_result,
            themes=themes_result,
            compose=compose_result,
        )

    # --- Fetch (unless offline export path or skip_fetch) ---
    try:
        if export_file is not None:
            skip_fetch = True
        if not skip_fetch:
            fetch_result = fetch_reviews(
                cfg,
                project_root=root,
                pull=fetch_pull,
                write_output=True,
                run_date=today,
            )
    except FetchError as exc:
        return _fail_stage("fetch", exc.reason)

    # --- Ingest + window ---
    try:
        ingest_result = ingest(
            cfg,
            export_file=Path(export_file) if export_file else None,
            run_date=today,
            project_root=root,
            write_output=True,
        )
    except IngestError as exc:
        return _fail_stage("ingest", exc.reason)

    # --- Privacy ---
    try:
        privacy_result = redact(
            ingest_result.reviews,
            config=cfg,
            project_root=root,
            write_output=True,
        )
    except PrivacyError as exc:
        return _fail_stage("privacy", exc.reason)

    if not privacy_result.reviews:
        return _fail_stage("validate", "empty_input:zero_in_window_reviews")

    # --- Themes ---
    try:
        themes_result = classify_and_rank(
            privacy_result.reviews,
            config=cfg,
            project_root=root,
            write_output=True,
        )
    except ThemesError as exc:
        return _fail_stage("themes", exc.reason)

    # --- Compose (do not write yet — gate decides publishable artifacts) ---
    meta = dict(themes_result.metadata)
    meta.setdefault(
        "earliest_kept",
        ingest_result.earliest_kept.isoformat() if ingest_result.earliest_kept else None,
    )
    meta.setdefault(
        "latest_kept",
        ingest_result.latest_kept.isoformat() if ingest_result.latest_kept else None,
    )
    try:
        compose_result = compose(
            themes_result.reviews,
            themes_result.pulse_clusters,
            config=cfg,
            project_root=root,
            write_output=False,
            window_start=themes_result.window_start or ingest_result.window_start,
            window_end=themes_result.window_end or ingest_result.window_end,
            review_count=len(privacy_result.reviews),
            metadata=meta,
            use_llm=use_llm,
            llm_complete=llm_complete,
        )
    except ComposeError as exc:
        return _fail_stage("compose", exc.reason)

    pulse = compose_result.pulse
    # Local run leaves delivery ids empty.
    pulse.doc_id = None
    pulse.doc_url = None
    pulse.draft_id = None
    note_text = compose_result.note_text
    local_payload = _local_payload(pulse)

    gate = validate(
        note_text,
        pulse,
        themes_result.reviews,
        config=cfg,
        delivery_payload=local_payload,
    )

    week = iso_week_key(pulse.window_end)
    finished_at = _utc_now_iso()

    if not gate.passed:
        # Leave any previous good pulse.txt untouched (EC-GATE-07).
        record = RunRecord(
            week=week,
            mode=resolved_mode,
            gate_result="fail",
            window_start=pulse.window_start,
            window_end=pulse.window_end,
            review_count=pulse.review_count,
            started_at=started_at,
            finished_at=finished_at,
            theme_counts=_theme_counts(themes_result),
            doc_id=None,
            doc_url=None,
            draft_id=None,
            last_step="validate",
            failed_rules=list(gate.failed_rules),
        )
        _apply_llm_audit(record)
        path = write_run_record(record, project_root=root)
        return RunResult(
            mode=resolved_mode,
            gate=gate,
            pulse=pulse,
            note_text=note_text,
            week=week,
            run_record=record,
            run_record_path=path,
            failed_stage="validate",
            stage_reason=";".join(gate.failed_rules),
            fetch=fetch_result,
            ingest=ingest_result,
            privacy=privacy_result,
            themes=themes_result,
            compose=compose_result,
            local_payload=local_payload,
        )

    # Gate pass: write publishable local artifacts.
    json_path, txt_path, md_path = write_pulse_artifacts(
        pulse,
        note_text,
        note_markdown=compose_result.note_markdown,
        output_dir=_out_dir(root),
    )
    compose_result.json_path = json_path
    compose_result.txt_path = txt_path
    compose_result.md_path = md_path

    record = RunRecord(
        week=week,
        mode="local" if resolved_mode == "local" else resolved_mode,
        gate_result="pass",
        window_start=pulse.window_start,
        window_end=pulse.window_end,
        review_count=pulse.review_count,
        started_at=started_at,
        finished_at=finished_at,
        theme_counts=_theme_counts(themes_result),
        doc_id=None,
        doc_url=None,
        draft_id=None,
        last_step="validate",
        failed_rules=[],
    )

    record.note_sha256 = note_sha256(note_text)
    record.note_md_sha256 = note_sha256(compose_result.note_markdown)
    _apply_llm_audit(record)
    record.mode = "local"
    delivery_reason: Optional[str] = None
    delivered = False
    delivery_payload_path: Optional[Path] = None

    path = write_run_record(record, project_root=root)

    if resolved_mode == "deliver":
        # Hand off to Phase 7: Python writes the MCP payload; the agent calls Docs/Gmail.
        try:
            _, delivery_payload_path = prepare_delivery(root=root, config=cfg)
        except DeliverError as exc:
            delivery_reason = exc.reason
        reloaded = load_run_record(root, week)
        if reloaded is not None:
            record = reloaded

    _assert_no_google_http_client()

    return RunResult(
        mode=record.mode,
        gate=gate,
        pulse=pulse,
        note_text=note_text,
        week=week,
        run_record=record,
        run_record_path=path,
        json_path=json_path,
        txt_path=txt_path,
        delivered=delivered,
        delivery_reason=delivery_reason,
        delivery_payload_path=delivery_payload_path,
        fetch=fetch_result,
        ingest=ingest_result,
        privacy=privacy_result,
        themes=themes_result,
        compose=compose_result,
        local_payload=local_payload,
        failed_stage="delivery" if delivery_reason else None,
        stage_reason=delivery_reason,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Groww weekly review pulse — local gate run and deliver hand-off.",
    )
    parser.add_argument(
        "--mode",
        choices=sorted(ALLOWED_RUN_MODES),
        default=None,
        help="local: stop after gate; deliver: write the Docs/Gmail MCP payload after gate.",
    )
    parser.add_argument(
        "--no-deliver",
        action="store_true",
        help="Force local mode even when default_run_mode is deliver.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to pipeline.yaml (default: config/pipeline.yaml).",
    )
    parser.add_argument(
        "--export",
        type=Path,
        default=None,
        help="Offline export path (skips fetch). Weekly path omits this.",
    )
    parser.add_argument(
        "--skip-fetch",
        action="store_true",
        help="Ingest the configured export_path without fetching.",
    )
    parser.add_argument(
        "--run-date",
        type=str,
        default=None,
        help="Window end date YYYY-MM-DD (default: today).",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Disable LLM wording for this run (template prose only).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    cfg = load_config(args.config) if args.config else load_config()
    run_date = date.fromisoformat(args.run_date) if args.run_date else None

    try:
        result = run_pipeline(
            config=cfg,
            mode=args.mode,
            no_deliver=args.no_deliver,
            export_file=args.export,
            skip_fetch=args.skip_fetch,
            run_date=run_date,
            use_llm=False if args.no_llm else None,
        )
    except RunError as exc:
        print(f"run failed: {exc.reason}", file=sys.stderr)
        return 1

    if result.failed_stage and result.failed_stage != "delivery":
        print(f"run failed at {result.failed_stage}: {result.stage_reason}", file=sys.stderr)
        if result.gate.failed_rules:
            print("failed rules:", file=sys.stderr)
            for rule in result.gate.failed_rules:
                print(f"  - {rule}", file=sys.stderr)
        return 1

    if not result.gate.passed:
        print("gate failed:", file=sys.stderr)
        for rule in result.gate.failed_rules:
            print(f"  - {rule}", file=sys.stderr)
        return 1

    assert result.txt_path is not None and result.run_record_path is not None
    print(f"gate passed ({result.mode})")
    print(f"pulse: {result.txt_path}")
    print(f"run record: {result.run_record_path}")
    if result.delivery_reason:
        print(f"delivery stopped: {result.delivery_reason}", file=sys.stderr)
        return 2
    payload_path = getattr(result, "delivery_payload_path", None)
    if payload_path is not None:
        print(f"delivery payload: {payload_path}")
        print("next: agent calls the Docs MCP tool, then `python src/deliver.py record-doc ...`")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
