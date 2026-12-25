"""Phase 8: acceptance checks and privacy spot-check (MCP mocked)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from src import acceptance
from src.deliver import draft_audit_path
from tests.test_deliver import ROOT, FakeMcp, _agent_deliver, _config, _local_pass, _note


def _failed(report: acceptance.AcceptanceReport) -> set[str]:
    return {check.name for check in report.checks if not check.passed}


def _mark_full_inbox_export(root: Path) -> None:
    """The fixture is a short offline export; make it look like a 10-week weekly pull."""
    path = root / "data" / "processed" / "windowed_reviews.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.update(
        export_path=str(root / "data" / "inbox" / "groww_reviews.csv"),
        short_export=False,
        earliest_kept="2026-10-08",
        latest_kept="2026-12-17",
        window_weeks=12,
    )
    path.write_text(json.dumps(payload), encoding="utf-8")


def _cfg():
    return _config(recipient="pulse-ops@groww-team.in")


def _delivered(root: Path) -> tuple[FakeMcp, str, str]:
    week = _local_pass(root, _cfg())
    mcp = FakeMcp()
    _agent_deliver(root, mcp, _cfg())
    _mark_full_inbox_export(root)
    (root / "docs").mkdir(exist_ok=True)
    shutil.copy(ROOT / "docs" / "runbook.md", root / "docs" / "runbook.md")
    doc = next(iter(mcp.docs.values()))
    return mcp, week, doc["body"]


def _run(root: Path, doc_body: str, week: str, **kwargs) -> acceptance.AcceptanceReport:
    return acceptance.run_acceptance(
        root=root,
        config=_cfg(),
        doc_body_text=doc_body,
        doc_title_text=kwargs.pop("title", f"Groww weekly pulse — {week}"),
        **kwargs,
    )


def test_delivered_week_passes_every_automated_check(tmp_path: Path) -> None:
    _, week, doc_body = _delivered(tmp_path)
    report = _run(tmp_path, doc_body, week)
    assert report.passed, [(c.name, c.detail) for c in report.checks if not c.passed]
    saved = json.loads((tmp_path / "data" / "runs" / f"{week}.acceptance.json").read_text(encoding="utf-8"))
    assert saved["automated_result"] == "pass"
    assert {item["eval"] for item in saved["human_pending"]} >= {"EV-QUAL-01", "EV-QUAL-04"}


def test_record_draft_archives_exact_gmail_payload(tmp_path: Path) -> None:
    mcp, week, _ = _delivered(tmp_path)
    audit = json.loads(draft_audit_path(tmp_path, week).read_text(encoding="utf-8"))
    sent = next(iter(mcp.drafts.values()))
    assert audit["body"] == sent["body"]
    assert audit["subject"] == sent["subject"]
    assert audit["draft_id"] == next(iter(mcp.drafts))


def test_fixture_export_fails_acceptance(tmp_path: Path) -> None:
    week = _local_pass(tmp_path, _cfg())
    _agent_deliver(tmp_path, FakeMcp(), _cfg())
    report = _run(tmp_path, _note(tmp_path), week)
    assert "export_and_window" in _failed(report)


def test_short_export_fails_window_check(tmp_path: Path) -> None:
    _, week, doc_body = _delivered(tmp_path)
    path = tmp_path / "data" / "processed" / "windowed_reviews.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload.update(earliest_kept="2026-11-10", short_export=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert "export_and_window" in _failed(_run(tmp_path, doc_body, week))


def test_doc_body_that_differs_fails(tmp_path: Path) -> None:
    _, week, doc_body = _delivered(tmp_path)
    assert "doc_matches_note" in _failed(_run(tmp_path, doc_body + "\nedited by hand", week))


def test_email_in_doc_fails_spot_check(tmp_path: Path) -> None:
    _, week, doc_body = _delivered(tmp_path)
    failed = _failed(_run(tmp_path, doc_body + "\ncontact someone@example.org", week))
    assert "spot_check_doc" in failed


def test_source_id_in_draft_fails_spot_check(tmp_path: Path) -> None:
    _, week, doc_body = _delivered(tmp_path)
    pulse = json.loads((tmp_path / "data" / "out" / "pulse.json").read_text(encoding="utf-8"))
    path = draft_audit_path(tmp_path, week)
    audit = json.loads(path.read_text(encoding="utf-8"))
    audit["body"] += pulse["quotes"][0]["source_id"]
    path.write_text(json.dumps(audit), encoding="utf-8")
    failed = _failed(_run(tmp_path, doc_body, week))
    assert {"spot_check_draft", "draft_payload"} <= failed


def test_draft_html_that_differs_from_pulse_md_fails(tmp_path: Path) -> None:
    _, week, doc_body = _delivered(tmp_path)
    path = draft_audit_path(tmp_path, week)
    audit = json.loads(path.read_text(encoding="utf-8"))
    assert audit["html_body"]
    audit["html_body"] = audit["html_body"].replace("<strong>", "<em>")
    path.write_text(json.dumps(audit), encoding="utf-8")
    assert "draft_payload" in _failed(_run(tmp_path, doc_body, week))


def test_wrong_doc_title_fails_packaging(tmp_path: Path) -> None:
    _, week, doc_body = _delivered(tmp_path)
    assert "doc_title_template" in _failed(_run(tmp_path, doc_body, week, title="Weekly pulse"))


def test_missing_draft_id_fails_run_record(tmp_path: Path) -> None:
    _, week, doc_body = _delivered(tmp_path)
    path = tmp_path / "data" / "runs" / f"{week}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["draft_id"] = None
    path.write_text(json.dumps(record), encoding="utf-8")
    assert "run_record_audit" in _failed(_run(tmp_path, doc_body, week))


def test_missing_runbook_fails(tmp_path: Path) -> None:
    _, week, doc_body = _delivered(tmp_path)
    (tmp_path / "docs" / "runbook.md").unlink()
    assert "operator_runbook" in _failed(_run(tmp_path, doc_body, week))


def test_real_src_has_no_google_client() -> None:
    assert acceptance.find_google_clients(ROOT / "src") == []


def test_google_rest_import_is_detected(tmp_path: Path) -> None:
    (tmp_path / "bad.py").write_text("from googleapiclient.discovery import build\n", encoding="utf-8")
    (tmp_path / "ok.py").write_text("import google_play_scraper\n", encoding="utf-8")
    assert acceptance.find_google_clients(tmp_path) == ["bad.py:import googleapiclient.discovery"]


def test_secret_in_config_is_detected(tmp_path: Path) -> None:
    (tmp_path / "pipeline.yaml").write_text("api_key: gsk_" + "a" * 30 + "\n", encoding="utf-8")
    assert acceptance.find_secrets([tmp_path]) == ["pipeline.yaml"]
    assert acceptance.find_secrets([ROOT / "config", ROOT / "src", ROOT / "docs"]) == []
