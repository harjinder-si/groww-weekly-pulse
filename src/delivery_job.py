"""Desk-triggered delivery jobs. Python never calls Google.

The operator clicks Create Doc or Create draft. This module writes a job on
the volume. A separate worker claims the job, calls the Google connector, and
records the ids through the existing delivery bookkeeping.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from src.deliver import (
    DELIVERY_FILENAME,
    STEP_DOCS_DONE,
    STEP_DOCS_PENDING,
    DeliverError,
    check_gate,
    load_run_record,
)

JOB_FILENAME = "delivery_job.json"
ACTION_CREATE_DOC = "create_doc"
ACTION_CREATE_DRAFT = "create_draft"
STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
ACTIVE_STATUSES = frozenset({STATUS_PENDING, STATUS_RUNNING})

_QUAL_EVALS = ("EV-QUAL-01", "EV-QUAL-02", "EV-QUAL-03", "EV-QUAL-04")
_QUALITY_FIT = frozenset({"fit", "pass"})
_job_lock = threading.Lock()


class DeliveryJobError(ValueError):
    """Named refusal when a desk click cannot start or advance a job."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def job_path(root: Path) -> Path:
    return root / "data" / "out" / JOB_FILENAME


def load_job(root: Path) -> Optional[dict[str, Any]]:
    path = job_path(root)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def save_job(root: Path, job: dict[str, Any]) -> dict[str, Any]:
    path = job_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(job, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return job


def clear_job(root: Path) -> None:
    path = job_path(root)
    if path.exists():
        path.unlink()


def job_is_active(job: Optional[dict[str, Any]], week: Optional[str] = None) -> bool:
    if not job or job.get("status") not in ACTIVE_STATUSES:
        return False
    if week and job.get("week") and job.get("week") != week:
        return False
    return True


def scores_fit(root: Path, week: str) -> bool:
    path = root / "data" / "runs" / f"{week}.quality.json"
    if not path.is_file():
        return False
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    items = stored.get("items") if isinstance(stored, dict) else None
    if not isinstance(items, dict):
        return False
    return all(str(items.get(eval_id) or "") in _QUALITY_FIT for eval_id in _QUAL_EVALS)


def _read_delivery(root: Path) -> dict[str, Any]:
    path = root / "data" / "out" / DELIVERY_FILENAME
    if not path.is_file():
        raise DeliveryJobError("job:delivery_payload_missing")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DeliveryJobError("job:delivery_payload_invalid") from exc
    if not isinstance(payload, dict):
        raise DeliveryJobError("job:delivery_payload_invalid")
    return payload


def _pulse_txt(root: Path) -> str:
    path = root / "data" / "out" / "pulse.txt"
    if not path.is_file():
        raise DeliveryJobError("gate_not_passed:artifacts_missing")
    return path.read_text(encoding="utf-8")


def _current_week_record(root: Path) -> tuple[str, Any]:
    try:
        week, _note, _pulse, record = check_gate(root)
    except DeliverError as exc:
        raise DeliveryJobError(exc.reason) from exc
    return week, record


def _refuse_if_active(root: Path, week: str) -> None:
    job = load_job(root)
    if job_is_active(job, week):
        raise DeliveryJobError("job:already_in_progress")


def request_create_doc(root: Path) -> dict[str, Any]:
    """Queue a Create Doc job after the note is scored and delivery is prepared."""
    with _job_lock:
        week, record = _current_week_record(root)
        if not scores_fit(root, week):
            raise DeliveryJobError("job:score_the_note_first")
        if record.last_step != STEP_DOCS_PENDING:
            raise DeliveryJobError(f"job:docs_not_pending:{record.last_step or 'none'}")
        payload = _read_delivery(root)
        docs = payload.get("docs") if isinstance(payload.get("docs"), dict) else None
        if payload.get("step") != "docs" or not docs or not docs.get("tool") or not docs.get("body"):
            raise DeliveryJobError("job:delivery_payload_missing")
        _refuse_if_active(root, week)
        job = {
            "week": week,
            "action": ACTION_CREATE_DOC,
            "status": STATUS_PENDING,
            "requested_at": _utc_now_iso(),
            "started_at": None,
            "finished_at": None,
            "error": None,
            "warning": None,
            "result": {},
        }
        return save_job(root, job)


def request_create_draft(root: Path) -> dict[str, Any]:
    """Queue a Create draft job after the Doc is recorded."""
    with _job_lock:
        week, record = _current_week_record(root)
        if record.last_step != STEP_DOCS_DONE:
            raise DeliveryJobError(f"job:docs_not_done:{record.last_step or 'none'}")
        payload = _read_delivery(root)
        gmail = payload.get("gmail") if isinstance(payload.get("gmail"), dict) else None
        if payload.get("step") != "gmail" or not gmail or not gmail.get("to") or not gmail.get("body"):
            raise DeliveryJobError("job:delivery_payload_missing")
        _refuse_if_active(root, week)
        job = {
            "week": week,
            "action": ACTION_CREATE_DRAFT,
            "status": STATUS_PENDING,
            "requested_at": _utc_now_iso(),
            "started_at": None,
            "finished_at": None,
            "error": None,
            "warning": None,
            "result": {},
        }
        return save_job(root, job)


def job_snapshot(root: Path) -> dict[str, Any]:
    """Worker and desk view of the current job, without Google credentials."""
    job = load_job(root)
    week = None
    last_step = None
    try:
        week, record = _current_week_record(root)
        last_step = record.last_step
    except DeliveryJobError:
        record = None
        pulse_path = root / "data" / "out" / "pulse.json"
        if pulse_path.is_file():
            try:
                pulse = json.loads(pulse_path.read_text(encoding="utf-8"))
                end = pulse.get("window_end")
                if isinstance(end, str) and end:
                    from datetime import date

                    iso = date.fromisoformat(end).isocalendar()
                    week = f"{iso.year}-W{iso.week:02d}"
                    loaded = load_run_record(root, week)
                    last_step = loaded.last_step if loaded else None
            except (OSError, ValueError, json.JSONDecodeError, KeyError):
                week = None
    if job and week and job.get("week") and job.get("week") != week:
        job = None
    delivery = None
    delivery_path = root / "data" / "out" / DELIVERY_FILENAME
    if delivery_path.is_file():
        try:
            loaded = json.loads(delivery_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                delivery = loaded
        except (OSError, json.JSONDecodeError):
            delivery = None
    pulse_txt = None
    txt_path = root / "data" / "out" / "pulse.txt"
    if txt_path.is_file():
        pulse_txt = txt_path.read_text(encoding="utf-8")
    return {
        "job": job,
        "week": week,
        "last_step": last_step,
        "delivery": delivery,
        "pulse_txt": pulse_txt,
        "scores_fit": bool(week and scores_fit(root, week)),
    }


def claim_job(root: Path) -> dict[str, Any]:
    """Mark a pending job running. A running job is returned so a restarted worker can finish."""
    with _job_lock:
        snapshot = job_snapshot(root)
        job = snapshot.get("job")
        if not isinstance(job, dict) or job.get("status") not in ACTIVE_STATUSES:
            raise DeliveryJobError("job:nothing_to_claim")
        if job.get("status") == STATUS_PENDING:
            job = dict(job)
            job["status"] = STATUS_RUNNING
            job["started_at"] = _utc_now_iso()
            save_job(root, job)
            snapshot["job"] = job
        return snapshot


def save_job_progress(root: Path, result: dict[str, Any], warning: Optional[str] = None) -> dict[str, Any]:
    """Keep a Doc or draft id if the worker created it but has not recorded it yet."""
    with _job_lock:
        job = load_job(root)
        if not job_is_active(job):
            raise DeliveryJobError("job:not_running")
        job = dict(job or {})
        stored = dict(job.get("result") or {})
        for key in ("doc_id", "doc_url", "draft_id"):
            value = result.get(key)
            if value:
                stored[key] = str(value)
        job["result"] = stored
        if warning:
            job["warning"] = warning
        return save_job(root, job)


def finish_job(
    root: Path,
    *,
    status: str,
    error: Optional[str] = None,
    warning: Optional[str] = None,
    result: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    with _job_lock:
        job = load_job(root)
        if not job:
            return None
        job = dict(job)
        job["status"] = status
        job["finished_at"] = _utc_now_iso()
        if error:
            job["error"] = error
        if warning:
            job["warning"] = warning
        if result:
            stored = dict(job.get("result") or {})
            stored.update({key: value for key, value in result.items() if value})
            job["result"] = stored
        return save_job(root, job)


def complete_active_job(root: Path, action: str, result: Optional[dict[str, Any]] = None) -> None:
    job = load_job(root)
    if job_is_active(job) and job and job.get("action") == action:
        finish_job(root, status=STATUS_DONE, result=result)


def fail_active_job(root: Path, action: str, reason: str) -> None:
    job = load_job(root)
    if job_is_active(job) and job and job.get("action") == action:
        finish_job(root, status=STATUS_FAILED, error=reason)
