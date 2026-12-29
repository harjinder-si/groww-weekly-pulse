"""Desk Create Doc / Create draft jobs. Pulse still never calls Google."""

from __future__ import annotations

import json
from pathlib import Path

from src.delivery_job import (
    DeliveryJobError,
    claim_job,
    load_job,
    request_create_doc,
    request_create_draft,
)
from src.web_data import delivery_payload, save_quality
from tests.test_web import QUAL_FIT, _seed_gated_artifacts, _seed_project, _update_record, _write_json


def _ready_for_doc(root: Path) -> None:
    _seed_project(root)
    _seed_gated_artifacts(root)
    _update_record(root, last_step="docs_pending")
    save_quality(root, QUAL_FIT)
    (root / "data" / "out" / "delivery.json").write_text(
        json.dumps(
            {
                "week": "2026-W52",
                "step": "docs",
                "docs": {
                    "action": "create",
                    "tool": "create_google_doc",
                    "title": "Groww weekly pulse — 2026-W52",
                    "format": "markdown",
                    "body": "# Groww weekly review pulse\nA short gated note for copy-off.\n",
                },
                "gmail": None,
            }
        ),
        encoding="utf-8",
    )


def test_create_doc_requires_scores_and_prepared_delivery(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    _seed_gated_artifacts(tmp_path)
    _update_record(tmp_path, last_step="docs_pending")
    try:
        request_create_doc(tmp_path)
        raise AssertionError("unscored note should refuse Create Doc")
    except DeliveryJobError as exc:
        assert exc.reason == "job:score_the_note_first"
    save_quality(tmp_path, QUAL_FIT)
    try:
        request_create_doc(tmp_path)
        raise AssertionError("incomplete delivery.json should refuse")
    except DeliveryJobError as exc:
        assert exc.reason == "job:delivery_payload_missing"


def test_create_doc_queues_a_job_and_claim_marks_it_running(tmp_path: Path) -> None:
    _ready_for_doc(tmp_path)
    job = request_create_doc(tmp_path)
    assert job["status"] == "pending"
    assert job["action"] == "create_doc"
    payload = delivery_payload(tmp_path)
    assert payload["actions"]["create_doc"]["enabled"] is False
    assert payload["actions"]["record_doc"]["enabled"] is False
    claimed = claim_job(tmp_path)
    assert claimed["job"]["status"] == "running"
    assert claimed["delivery"]["docs"]["tool"] == "create_google_doc"
    assert "short gated note" in claimed["pulse_txt"]


def test_create_draft_requires_a_recorded_doc(tmp_path: Path) -> None:
    _ready_for_doc(tmp_path)
    try:
        request_create_draft(tmp_path)
        raise AssertionError("draft should wait for the Doc")
    except DeliveryJobError as exc:
        assert "docs_not_done" in exc.reason
    _update_record(
        tmp_path,
        last_step="docs_done",
        doc_id="doc-1",
        doc_url="https://docs.google.com/document/d/doc-1/edit",
    )
    _write_json(
        tmp_path / "data" / "out" / "delivery.json",
        {
            "week": "2026-W52",
            "step": "gmail",
            "docs": None,
            "gmail": {
                "tool": "create_gmail_draft",
                "to": ["pulse-ops@groww-team.in"],
                "subject": "Groww weekly pulse — 2026-W52",
                "body": "note\n\nhttps://docs.google.com/document/d/doc-1/edit\n",
            },
        },
    )
    job = request_create_draft(tmp_path)
    assert job["action"] == "create_draft"
    assert load_job(tmp_path)["status"] == "pending"
