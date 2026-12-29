"""Operator console data layer: stakeholder privacy and hybrid config."""

from __future__ import annotations

import http.client
import json
import shutil
import threading
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from src.deliver import note_sha256
from src.note_markdown import plain_text
from src.web import (
    build_server,
    hosted_mode,
    listen_host,
    listen_port,
    main,
    tokens_match,
    volume_store_warning,
)
from src.web_data import (
    WebDataError,
    artifacts_payload,
    ensure_data_dirs,
    gate_payload,
    list_reviews,
    public_page_payload,
    save_editable_config,
    delivery_actions,
    delivery_payload,
    save_quality,
    workflow_payload,
)

ROOT = Path(__file__).resolve().parent.parent


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _seed_project(root: Path) -> None:
    (root / "config").mkdir(parents=True)
    shutil.copy(ROOT / "config" / "pipeline.yaml", root / "config" / "pipeline.yaml")
    _write_json(
        root / "data" / "out" / "pulse.json",
        {
            "window_start": "2026-09-30",
            "window_end": "2026-12-22",
            "review_count": 12,
            "summary": "Withdrawals and KYC dominate this window.",
            "summary_source": "template",
            "themes": [
                {
                    "theme": "Withdrawals",
                    "count": 4,
                    "average_rating": 2.0,
                    "low_rating_count": 3,
                }
            ],
            "theme_insights": {"Withdrawals": "Payouts stay pending."},
            "quotes": [
                {
                    "theme": "Withdrawals",
                    "text": "Withdrawal stays pending for more than a day after I request it.",
                    "source_id": "abc123source",
                }
            ],
            "actions": [
                {
                    "theme": "Withdrawals",
                    "text": "Support: Withdrawals – (3 low-rated reviews) clear pending payouts this week.",
                    "evidence_count": 3,
                    "source": "template",
                }
            ],
            "word_count": 40,
            "doc_id": "secret-doc",
            "doc_url": "https://example.invalid/doc",
            "draft_id": "draft-1",
        },
    )
    _write_json(
        root / "data" / "processed" / "themed_reviews.json",
        {
            "themed_count": 1,
            "unthemed_count": 1,
            "reviews": [
                {
                    "id": "abc123source",
                    "rating": 1,
                    "title": None,
                    "text": "Withdrawal stays pending for more than a day after I request it.",
                    "date": "2026-12-20",
                    "theme": "Withdrawals",
                    "Reviewer Name": "Should Never Appear",
                },
                {
                    "id": "other",
                    "rating": 5,
                    "title": "Great app",
                    "text": "The charts load quickly and I can place an order without fuss today.",
                    "date": "2026-12-21",
                    "theme": "unthemed",
                },
            ],
        },
    )


def test_public_pulse_hides_source_id_and_delivery_ids(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    payload = public_page_payload(tmp_path)
    blob = json.dumps(payload)
    assert payload["ready"] is True
    assert "source_id" not in blob
    assert "abc123source" not in blob
    assert "secret-doc" not in blob
    assert "draft-1" not in blob
    assert payload["pulse"]["quotes"][0]["text"].startswith("Withdrawal stays pending")


def test_review_explorer_drops_identity_and_filters(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    page = list_reviews(tmp_path, theme="Withdrawals")
    blob = json.dumps(page)
    assert page["total"] == 1
    assert "Reviewer Name" not in blob
    assert "Should Never Appear" not in blob
    assert page["reviews"][0]["theme"] == "Withdrawals"


def test_hybrid_config_saves_only_editable_fields(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    original = (tmp_path / "config" / "pipeline.yaml").read_text(encoding="utf-8")
    saved = save_editable_config(
        tmp_path,
        {
            "window_weeks": 10,
            "recipient": "pulse-ops@groww-team.in",
            "default_run_mode": "local",
            "llm_enabled": False,
        },
    )
    text = (tmp_path / "config" / "pipeline.yaml").read_text(encoding="utf-8")
    assert saved["editable"]["window_weeks"] == 10
    assert saved["editable"]["recipient"] == "pulse-ops@groww-team.in"
    assert saved["editable"]["llm_enabled"] is False
    assert "window_weeks: 10" in text
    assert "package_id: com.nextbillion.groww" in text
    assert "max_themes: 5" in text
    assert "# Groww Weekly Review Pulse" in original


def test_hybrid_config_rejects_locked_or_out_of_range_values(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    before = (tmp_path / "config" / "pipeline.yaml").read_text(encoding="utf-8")
    try:
        save_editable_config(tmp_path, {"max_themes": 4})
        raise AssertionError("locked key should fail")
    except WebDataError as exc:
        assert "readonly_or_unknown" in exc.reason
    try:
        save_editable_config(tmp_path, {"window_weeks": 7})
        raise AssertionError("out of range window should fail")
    except WebDataError as exc:
        assert "window_weeks_out_of_range" in exc.reason
    after = (tmp_path / "config" / "pipeline.yaml").read_text(encoding="utf-8")
    assert after == before


def test_gate_review_desk_shows_source_and_peer_reviews(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    themed_path = tmp_path / "data" / "processed" / "themed_reviews.json"
    themed = json.loads(themed_path.read_text(encoding="utf-8"))
    themed["reviews"].append(
        {
            "id": "peer-1",
            "rating": 2,
            "title": None,
            "text": "Payout still pending after two days and no update in the app.",
            "date": "2026-12-19",
            "theme": "Withdrawals",
        }
    )
    themed_path.write_text(json.dumps(themed), encoding="utf-8")
    payload = gate_payload(tmp_path)
    desk = payload["review_desk"]
    blob = json.dumps(desk)
    assert desk["quotes"][0]["source_review"]["text"].startswith("Withdrawal stays pending")
    assert desk["quotes"][0]["peer_reviews"][0]["id"] == "peer-1"
    assert "Should Never Appear" not in blob
    public = json.dumps(public_page_payload(tmp_path))
    assert "source_id" not in public
    assert "peer-1" not in public


def test_quality_save_returns_saved_and_rerun_next_step(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    saved = save_quality(
        tmp_path,
        {
            "EV-QUAL-01": "unfit",
            "EV-QUAL-02": "fit",
            "EV-QUAL-03": "fit",
            "EV-QUAL-04": "fit",
            "EV-DEL-03": "pending",
            "EV-DEL-04": "pending",
        },
    )
    assert saved["saved"] is True
    assert saved["updated_at"]
    assert saved["items"][0]["result"] == "unfit"
    assert saved["next_step"]["code"] in {"rerun_classification", "rerun_pipeline"}
    assert saved["next_step"]["rerun"] is True


NOTE_MD = "# Groww weekly review pulse\nA short gated note for copy-off.\n"
NOTE_TXT = plain_text(NOTE_MD)


def _seed_gated_artifacts(root: Path) -> None:
    out = root / "data" / "out"
    runs = root / "data" / "runs"
    out.mkdir(parents=True, exist_ok=True)
    runs.mkdir(parents=True, exist_ok=True)
    (out / "pulse.md").write_text(NOTE_MD, encoding="utf-8", newline="\n")
    (out / "pulse.txt").write_text(NOTE_TXT, encoding="utf-8", newline="\n")
    pulse_path = out / "pulse.json"
    pulse = json.loads(pulse_path.read_text(encoding="utf-8")) if pulse_path.is_file() else {}
    pulse.update(
        {
            "window_start": "2026-09-30",
            "window_end": "2026-12-22",
            "review_count": 12,
            "word_count": 8,
            "quotes": pulse.get("quotes")
            or [{"theme": "Withdrawals", "text": "Withdrawal stays pending.", "source_id": "abc123source"}],
        }
    )
    pulse_path.write_text(json.dumps(pulse), encoding="utf-8")
    (out / "delivery.json").write_text(json.dumps({"step": "docs", "week": "2026-W52"}), encoding="utf-8")
    (runs / "2026-W52.json").write_text(
        json.dumps(
            {
                "week": "2026-W52",
                "mode": "local",
                "gate_result": "pass",
                "window_start": "2026-09-30",
                "window_end": "2026-12-22",
                "review_count": 12,
                "note_sha256": note_sha256(NOTE_TXT),
                "note_md_sha256": note_sha256(NOTE_MD),
            }
        ),
        encoding="utf-8",
    )


QUAL_FIT = {f"EV-QUAL-0{n}": "fit" for n in range(1, 5)}


def _update_record(root: Path, **fields: object) -> None:
    path = root / "data" / "runs" / "2026-W52.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record.update(fields)
    path.write_text(json.dumps(record), encoding="utf-8")


def _write_quality(root: Path, items: dict[str, str], updated_at: str) -> None:
    _write_json(
        root / "data" / "runs" / "2026-W52.quality.json",
        {"week": "2026-W52", "items": items, "updated_at": updated_at},
    )


def _statuses(flow: dict) -> dict[str, str]:
    return {step["id"]: step["status"] for step in flow["steps"]}


def test_workflow_starts_at_run_without_a_note(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir(parents=True)
    shutil.copy(ROOT / "config" / "pipeline.yaml", tmp_path / "config" / "pipeline.yaml")
    flow = workflow_payload(tmp_path)
    assert flow["current"] == "run"
    assert flow["next"]["view"] == "week"
    assert flow["final_unlocked"] is False


def test_workflow_failed_run_points_back_to_this_week(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    _seed_gated_artifacts(tmp_path)
    flow = workflow_payload(tmp_path, {"status": "fail", "message": "run failed at fetch: timeout"})
    assert flow["current"] == "run"
    assert _statuses(flow)["run"] == "failed"
    assert "timeout" in flow["next"]["detail"]


def test_workflow_asks_for_scores_then_rerun_on_unfit(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    _seed_gated_artifacts(tmp_path)
    flow = workflow_payload(tmp_path)
    assert flow["current"] == "score"
    assert flow["next"]["view"] == "gate"
    save_quality(tmp_path, {**QUAL_FIT, "EV-QUAL-02": "unfit"})
    flow = workflow_payload(tmp_path)
    assert _statuses(flow)["score"] == "failed"
    assert flow["next"]["rerun"] is True


def test_workflow_ignores_final_scores_before_doc_and_draft_exist(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    _seed_gated_artifacts(tmp_path)
    _update_record(tmp_path, last_step="docs_pending")
    save_quality(tmp_path, {**QUAL_FIT, "EV-DEL-03": "fail", "EV-DEL-04": "fail"})
    flow = workflow_payload(tmp_path)
    assert flow["current"] == "doc"
    assert _statuses(flow)["doc"] == "current"
    assert flow["next"]["view"] == "delivery"
    assert flow["final_unlocked"] is False


def test_workflow_doc_done_asks_for_draft(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    _seed_gated_artifacts(tmp_path)
    _update_record(
        tmp_path,
        last_step="docs_done",
        doc_id="doc-1",
        doc_url="https://docs.google.com/document/d/doc-1/edit",
    )
    save_quality(tmp_path, QUAL_FIT)
    flow = workflow_payload(tmp_path)
    assert flow["current"] == "draft"
    assert _statuses(flow)["doc"] == "done"


def test_workflow_final_check_counts_only_scores_after_the_draft(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    _seed_gated_artifacts(tmp_path)
    _update_record(
        tmp_path,
        last_step="complete",
        doc_id="doc-1",
        doc_url="https://docs.google.com/document/d/doc-1/edit",
        draft_id="draft-9",
        finished_at="2026-12-28T15:00:00+00:00",
    )
    all_fit = {**QUAL_FIT, "EV-DEL-03": "fit", "EV-DEL-04": "fit"}
    _write_quality(tmp_path, all_fit, "2026-12-28T14:00:00+00:00")
    flow = workflow_payload(tmp_path)
    assert flow["current"] == "final"
    assert flow["final_unlocked"] is True
    assert flow["final_scores_current"] is False

    _write_quality(tmp_path, {**all_fit, "EV-DEL-03": "fail"}, "2026-12-28T16:00:00+00:00")
    flow = workflow_payload(tmp_path)
    assert _statuses(flow)["final"] == "failed"
    assert flow["next"]["view"] == "delivery"

    _write_quality(tmp_path, all_fit, "2026-12-28T16:30:00+00:00")
    flow = workflow_payload(tmp_path)
    assert flow["current"] == "accepted"
    assert set(_statuses(flow).values()) == {"done"}


def _enabled(actions: dict) -> set[str]:
    return {name for name, spec in actions.items() if spec["enabled"]}


def test_delivery_after_a_failed_doc_only_allows_prepare() -> None:
    actions = delivery_actions(True, "docs_failed")
    assert _enabled(actions) == {"prepare"}
    assert actions["prepare"]["primary"] is True
    assert "marked failed" in actions["record_doc"]["reason"]
    assert "Prepare delivery" in actions["record_draft"]["reason"]


def test_delivery_buttons_follow_the_step() -> None:
    assert _enabled(delivery_actions(True, "validate")) == {"prepare"}
    assert _enabled(delivery_actions(True, "docs_pending")) == {"create_doc", "record_doc", "record_doc_failed"}
    assert "already prepared" in delivery_actions(True, "docs_pending")["prepare"]["reason"]
    assert _enabled(delivery_actions(True, "docs_pending", scores_fit=False)) == {"record_doc", "record_doc_failed"}
    assert "Score the note" in delivery_actions(True, "docs_pending", scores_fit=False)["create_doc"]["reason"]
    assert _enabled(delivery_actions(True, "docs_pending", job_active=True)) == set()
    assert _enabled(delivery_actions(True, "docs_done")) == {"create_draft", "record_draft", "record_draft_failed"}
    assert _enabled(delivery_actions(True, "gmail_failed")) == {"prepare"}
    assert _enabled(delivery_actions(False, "docs_pending")) == set()


def test_complete_delivery_reopens_prepare_only_when_final_check_fails() -> None:
    complete = delivery_actions(True, "complete")
    assert _enabled(complete) == set()
    assert "Final check" in complete["prepare"]["reason"]
    accepted = delivery_actions(True, "complete", accepted=True)
    assert _enabled(accepted) == set()
    assert "accepted" in accepted["prepare"]["reason"]
    redo = delivery_actions(True, "complete", redo_delivery=True)
    assert _enabled(redo) == {"prepare"}
    assert redo["prepare"]["primary"] is True


def test_delivery_marks_an_earlier_doc_as_not_current(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    _seed_gated_artifacts(tmp_path)
    old_doc = {"doc_id": "doc-1", "doc_url": "https://docs.google.com/document/d/doc-1/edit"}
    _update_record(tmp_path, last_step="docs_failed", **old_doc)
    payload = delivery_payload(tmp_path)
    assert payload["doc_is_current"] is False
    assert _enabled(payload["actions"]) == {"prepare"}
    _update_record(tmp_path, last_step="docs_done", **old_doc)
    assert delivery_payload(tmp_path)["doc_is_current"] is True


def test_delivery_payload_reopens_prepare_after_a_failed_final_check(tmp_path: Path) -> None:
    _seed_project(tmp_path)
    _seed_gated_artifacts(tmp_path)
    _update_record(
        tmp_path,
        last_step="complete",
        doc_id="doc-1",
        doc_url="https://docs.google.com/document/d/doc-1/edit",
        draft_id="draft-9",
        finished_at="2026-12-28T15:00:00+00:00",
    )
    _write_quality(tmp_path, {**QUAL_FIT, "EV-DEL-03": "fit", "EV-DEL-04": "fit"}, "2026-12-28T16:00:00+00:00")
    assert _enabled(delivery_payload(tmp_path)["actions"]) == set()
    _write_quality(tmp_path, {**QUAL_FIT, "EV-DEL-03": "fit", "EV-DEL-04": "fail"}, "2026-12-28T16:30:00+00:00")
    assert _enabled(delivery_payload(tmp_path)["actions"]) == {"prepare"}


class _Server:
    def __init__(self, root: Path) -> None:
        self.server = build_server(host="127.0.0.1", port=0, project_root=root)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        redirect: bool = False,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        payload = response.read()
        status = response.status
        header_map = {key.lower(): value for key, value in response.getheaders()}
        conn.close()
        if redirect and status in {301, 302, 303, 307, 308}:
            location = header_map.get("location") or "/"
            cookie = header_map.get("set-cookie")
            next_headers = dict(headers or {})
            if cookie:
                next_headers["Cookie"] = cookie.split(";", 1)[0]
            return self.request(method, location, headers=next_headers)
        return status, header_map, payload


def _clear_hosted_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("PORT", "RENDER", "PULSE_HOSTED", "RAILWAY_ENVIRONMENT", "RAILWAY_VOLUME_MOUNT_PATH"):
        monkeypatch.delenv(name, raising=False)


def test_listen_defaults_and_hosted_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_hosted_env(monkeypatch)
    assert listen_port() == 8765
    assert listen_host() == "127.0.0.1"
    assert hosted_mode() is False
    monkeypatch.setenv("PORT", "10000")
    assert listen_port() == 10000
    assert listen_port(8765) == 8765
    monkeypatch.setenv("PULSE_HOSTED", "1")
    assert hosted_mode() is True
    assert listen_host() == "0.0.0.0"
    monkeypatch.delenv("PULSE_HOSTED")
    monkeypatch.setenv("RENDER", "true")
    assert hosted_mode() is True
    assert listen_host() == "0.0.0.0"
    monkeypatch.delenv("RENDER")
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    assert hosted_mode() is True
    assert listen_host() == "0.0.0.0"


def test_railway_volume_warning_requires_mount_at_project_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_hosted_env(monkeypatch)
    assert volume_store_warning(tmp_path) is None
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    assert volume_store_warning(tmp_path) == "railway_volume_missing: mount a volume at /app/data"
    expected = (tmp_path / "data").resolve()
    expected.mkdir()
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(expected))
    assert volume_store_warning(tmp_path) is None
    monkeypatch.setenv("RAILWAY_VOLUME_MOUNT_PATH", str(tmp_path / "elsewhere"))
    warning = volume_store_warning(tmp_path)
    assert warning is not None
    assert warning.startswith("railway_volume_mismatch:")


def test_local_main_still_refuses_non_localhost(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_hosted_env(monkeypatch)
    assert main(["--host", "0.0.0.0", "--port", "8765"]) == 1


def test_tokens_match_is_length_safe() -> None:
    assert tokens_match("same-token", "same-token") is True
    assert tokens_match("short", "much-longer-token") is False
    assert tokens_match(None, "token") is False
    assert tokens_match("token", "") is False


def test_boot_creates_empty_data_dirs(tmp_path: Path) -> None:
    ensure_data_dirs(tmp_path)
    for name in ("inbox", "processed", "out", "runs"):
        assert (tmp_path / "data" / name).is_dir()
    server = _Server(tmp_path)
    try:
        status, _, body = server.request("GET", "/health")
        assert status == 200
        assert json.loads(body)["ok"] is True
        status, _, body = server.request("GET", "/api/public/pulse")
        assert status == 200
        payload = json.loads(body)
        assert payload["ready"] is False
        assert payload["pulse"] is None
    finally:
        server.close()


def test_local_desk_stays_open_without_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_hosted_env(monkeypatch)
    _seed_project(tmp_path)
    server = _Server(tmp_path)
    try:
        status, _, _ = server.request("GET", "/")
        assert status == 200
        status, _, body = server.request("GET", "/api/reviews")
        assert status == 200
        assert json.loads(body)["total"] == 2
        status, _, _ = server.request("GET", "/health")
        assert status == 200
        status, _, _ = server.request("GET", "/pulse")
        assert status == 200
    finally:
        server.close()


def test_gated_artifacts_download_after_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_hosted_env(monkeypatch)
    _seed_project(tmp_path)
    _seed_gated_artifacts(tmp_path)
    (tmp_path / "data" / "inbox").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "inbox" / "groww_reviews.csv").write_text("Score,Review Text,Review Date\n", encoding="utf-8")
    manifest = artifacts_payload(tmp_path)
    assert manifest["ready"] is True
    assert manifest["bundle"] == "/api/artifacts.zip"
    assert manifest["store"] == "data"
    assert manifest["session_only"] is False
    server = _Server(tmp_path)
    try:
        status, headers, body = server.request("GET", "/api/artifacts/pulse.md")
        assert status == 200
        assert "attachment" in headers.get("content-disposition", "")
        assert body.decode("utf-8") == NOTE_MD
        status, _, body = server.request("GET", "/api/artifacts.zip")
        assert status == 200
        with zipfile.ZipFile(BytesIO(body)) as archive:
            names = set(archive.namelist())
        assert {"pulse.md", "pulse.txt", "pulse.json", "delivery.json", "2026-W52.json"} <= names
    finally:
        server.close()


def test_hosted_lock_protects_operator_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token = "operator-secret-token"
    _clear_hosted_env(monkeypatch)
    monkeypatch.setenv("PULSE_HOSTED", "1")
    monkeypatch.setenv("PULSE_OPERATOR_TOKEN", token)
    _seed_project(tmp_path)
    _seed_gated_artifacts(tmp_path)
    server = _Server(tmp_path)
    try:
        status, _, body = server.request("GET", "/health")
        assert status == 200
        status, _, _ = server.request("GET", "/pulse")
        assert status == 200
        status, _, body = server.request("GET", "/api/public/pulse")
        assert status == 200
        public = json.loads(body)
        blob = json.dumps(public)
        assert public["ready"] is True
        assert "source_id" not in blob
        assert "abc123source" not in blob
        status, _, body = server.request("GET", "/")
        assert status == 401
        status, _, body = server.request("GET", "/api/reviews")
        assert status == 401
        assert json.loads(body)["error"] == "unauthorized"
        status, _, _ = server.request("GET", "/api/artifacts/pulse.md")
        assert status == 401
        status, _, _ = server.request("GET", "/api/reviews", headers={"Authorization": f"Bearer {token}"})
        assert status == 200
        status, headers, _ = server.request("GET", f"/?token={token}")
        assert status == 302
        assert "pulse_operator=" in headers.get("set-cookie", "")
        status, _, html = server.request("GET", f"/?token={token}", redirect=True)
        assert status == 200
        assert b"Operator console" in html or b"Groww Pulse" in html
        status, _, _ = server.request(
            "GET",
            "/api/reviews",
            headers={"Cookie": f"pulse_operator={token}"},
        )
        assert status == 200
        status, _, _ = server.request("GET", "/api/reviews", headers={"Authorization": "Bearer wrong-token-value"})
        assert status == 401
        status, headers, _ = server.request(
            "GET",
            f"/?token={token}",
            headers={"Cookie": "pulse_operator=stale-wrong-token"},
        )
        assert status == 302
        assert "pulse_operator=" in headers.get("set-cookie", "")
        status, _, _ = server.request(
            "GET",
            "/api/reviews",
            headers={"Cookie": "pulse_operator=stale-wrong-token", "Authorization": f"Bearer {token}"},
        )
        assert status == 200
    finally:
        server.close()


def test_hosted_without_operator_token_keeps_desk_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_hosted_env(monkeypatch)
    monkeypatch.setenv("PULSE_HOSTED", "1")
    monkeypatch.delenv("PULSE_OPERATOR_TOKEN", raising=False)
    _seed_project(tmp_path)
    server = _Server(tmp_path)
    try:
        status, _, _ = server.request("GET", "/api/reviews")
        assert status == 401
        status, _, _ = server.request("GET", "/pulse")
        assert status == 200
        status, _, _ = server.request("GET", "/health")
        assert status == 200
    finally:
        server.close()


def test_railway_environment_locks_operator_desk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "operator-secret-token"
    _clear_hosted_env(monkeypatch)
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    monkeypatch.setenv("PULSE_OPERATOR_TOKEN", token)
    _seed_project(tmp_path)
    server = _Server(tmp_path)
    try:
        status, _, _ = server.request("GET", "/health")
        assert status == 200
        status, _, _ = server.request("GET", "/pulse")
        assert status == 200
        status, _, body = server.request("GET", "/api/reviews")
        assert status == 401
        assert json.loads(body)["error"] == "unauthorized"
        status, _, _ = server.request("GET", "/api/reviews", headers={"Authorization": f"Bearer {token}"})
        assert status == 200
    finally:
        server.close()
