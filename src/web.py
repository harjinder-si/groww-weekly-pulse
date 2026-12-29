"""
Operator console and stakeholder pulse page.

  python src/web.py
  python src/web.py --port 8765

Local runs bind to 127.0.0.1. Hosted runs (PULSE_HOSTED=1, RAILWAY_ENVIRONMENT,
or RENDER) bind to 0.0.0.0 and read PORT from the environment. Weekly files
write to project data/, which on Railway is /app/data when the volume is
mounted there. Python never calls Google. Delivery prepare writes the same MCP
payload as `python src/deliver.py prepare`. Create Doc and Create draft queue a
job for the separate delivery worker. The pulse process still never calls Google.
Mail is never sent.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import sys
import threading
import traceback
from datetime import date, datetime, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, quote, unquote, urlparse

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.deliver import DeliverError
from src.deliver import prepare as prepare_delivery
from src.deliver import record_doc, record_doc_failed, record_draft, record_draft_failed
from src.delivery_job import (
    ACTION_CREATE_DOC,
    ACTION_CREATE_DRAFT,
    DeliveryJobError,
    claim_job,
    clear_job,
    complete_active_job,
    fail_active_job,
    job_snapshot,
    request_create_doc,
    request_create_draft,
    save_job_progress,
)
from src.run import RunError, run_pipeline
from src.web_data import (
    WebDataError,
    artifacts_payload,
    config_payload,
    delivery_payload,
    ensure_data_dirs,
    gate_payload,
    gated_artifact_bundle,
    history_payload,
    list_reviews,
    load_cfg,
    operator_pulse_payload,
    overview_payload,
    public_page_payload,
    resolve_artifact,
    save_editable_config,
    save_quality,
)

WEB_DIR = _ROOT / "web"
DEFAULT_HOST = "127.0.0.1"
HOSTED_HOST = "0.0.0.0"
DEFAULT_PORT = 8765
MAX_BODY_BYTES = 64_000
OPERATOR_COOKIE = "pulse_operator"
PUBLIC_PATHS = frozenset({"/health", "/pulse", "/pulse.html", "/api/public/pulse"})
_TOKEN_QUERY_RE = re.compile(r"([?&]token=)[^&\s\"]+", re.IGNORECASE)
_BEARER_RE = re.compile(r"(Bearer\s+)\S+", re.IGNORECASE)

_run_lock = threading.Lock()
_run_state: dict[str, Any] = {
    "status": "idle",
    "started_at": None,
    "finished_at": None,
    "message": None,
    "week": None,
    "gate_result": None,
    "failed_rules": [],
    "skip_fetch": None,
    "run_date": None,
    "mode": None,
    "no_llm": None,
    "llm_used": None,
    "llm_prompt_tokens": None,
    "llm_completion_tokens": None,
    "llm_total_tokens": None,
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _project_root() -> Path:
    return _ROOT


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def hosted_mode() -> bool:
    """True when PULSE_HOSTED is set, or Railway/Render is hosting the process."""
    if _env_flag("PULSE_HOSTED"):
        return True
    if os.environ.get("RAILWAY_ENVIRONMENT", "").strip():
        return True
    return bool(os.environ.get("RENDER", "").strip())


def volume_store_warning(root: Optional[Path] = None) -> Optional[str]:
    """Warn when Railway is hosting without the volume mounted at project data/."""
    if not os.environ.get("RAILWAY_ENVIRONMENT", "").strip():
        return None
    expected = ((root or _project_root()) / "data").resolve()
    mount = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    if not mount:
        return "railway_volume_missing: mount a volume at /app/data"
    actual = Path(mount).resolve()
    if actual != expected:
        return f"railway_volume_mismatch:{actual}!={expected}"
    return None


def operator_lock_enabled() -> bool:
    """Hosted desks require PULSE_OPERATOR_TOKEN. Localhost stays open."""
    return hosted_mode()


def listen_host() -> str:
    return HOSTED_HOST if hosted_mode() else DEFAULT_HOST


def listen_port(cli_port: Optional[int] = None) -> int:
    if cli_port is not None:
        return cli_port
    raw = os.environ.get("PORT", "").strip()
    if not raw:
        return DEFAULT_PORT
    try:
        port = int(raw)
    except ValueError as exc:
        raise ValueError(f"invalid_port:{raw}") from exc
    if port <= 0 or port > 65535:
        raise ValueError(f"invalid_port:{raw}")
    return port


def tokens_match(provided: Optional[str], expected: Optional[str]) -> bool:
    """Constant-time compare. Missing values never match."""
    if not provided or not expected:
        return False
    left = provided.encode("utf-8")
    right = expected.encode("utf-8")
    if len(left) != len(right):
        hmac.compare_digest(right, right)
        return False
    return hmac.compare_digest(left, right)


def _snapshot_run() -> dict[str, Any]:
    with _run_lock:
        return dict(_run_state)


def _set_run(**fields: Any) -> None:
    with _run_lock:
        _run_state.update(fields)


def _execute_run(options: dict[str, Any], root: Path) -> None:
    try:
        cfg = load_cfg(root)
        run_date = None
        if options.get("run_date"):
            run_date = date.fromisoformat(str(options["run_date"]))
        result = run_pipeline(
            config=cfg,
            mode=str(options.get("mode") or "local"),
            project_root=root,
            skip_fetch=bool(options.get("skip_fetch")),
            run_date=run_date,
            use_llm=False if options.get("no_llm") else None,
        )
        record = result.run_record
        if result.passed:
            message = f"gate passed ({result.mode})"
            status = "ok"
        else:
            status = "fail"
            reason = result.stage_reason or ",".join(result.gate.failed_rules) or "run_failed"
            stage = result.failed_stage or "validate"
            message = f"run failed at {stage}: {reason}"
        _set_run(
            status=status,
            started_at=(record.started_at if record and record.started_at else _snapshot_run().get("started_at")),
            finished_at=(record.finished_at if record and record.finished_at else _utc_now_iso()),
            message=message,
            week=result.week,
            gate_result=record.gate_result if record else None,
            failed_rules=list(result.gate.failed_rules),
            llm_used=record.llm_used if record else None,
            llm_prompt_tokens=record.llm_prompt_tokens if record else None,
            llm_completion_tokens=record.llm_completion_tokens if record else None,
            llm_total_tokens=record.llm_total_tokens if record else None,
        )
    except (RunError, ValueError) as exc:
        reason = getattr(exc, "reason", str(exc))
        _set_run(
            status="fail",
            finished_at=_utc_now_iso(),
            message=str(reason),
            failed_rules=[str(reason)],
        )
    except Exception:
        _set_run(
            status="fail",
            finished_at=_utc_now_iso(),
            message="run_crashed",
            failed_rules=["run_crashed"],
        )
        traceback.print_exc()


class PulseHandler(BaseHTTPRequestHandler):
    server_version = "GrowwPulseUI/0.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        message = format % args
        message = _TOKEN_QUERY_RE.sub(r"\1***", message)
        message = _BEARER_RE.sub(r"\1***", message)
        sys.stderr.write("%s - %s\n" % (self.address_string(), message))

    @property
    def root(self) -> Path:
        return getattr(self.server, "project_root", _project_root())

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if path == "/health":
                self._json(200, {"ok": True, "status": "ok"})
                return
            if not self._authorize_operator(path, query):
                return
            if path in {"/", "/index.html"}:
                self._send_file(WEB_DIR / "index.html", "text/html; charset=utf-8")
                return
            if path in {"/pulse", "/pulse.html"}:
                self._send_file(WEB_DIR / "pulse.html", "text/html; charset=utf-8")
                return
            if path.startswith("/static/"):
                self._send_static(path[len("/static/") :])
                return
            if path == "/api/overview":
                payload = overview_payload(self.root, _snapshot_run())
                payload["hosted"] = hosted_mode()
                payload["artifacts"] = artifacts_payload(self.root)
                self._json(200, payload)
                return
            if path == "/api/pulse":
                payload = operator_pulse_payload(self.root)
                self._json(200, {"ready": payload is not None, "pulse": payload})
                return
            if path == "/api/public/pulse":
                self._json(200, public_page_payload(self.root))
                return
            if path == "/api/gate":
                self._json(200, gate_payload(self.root))
                return
            if path == "/api/delivery":
                self._json(200, delivery_payload(self.root))
                return
            if path == "/api/delivery/job":
                self._json(200, job_snapshot(self.root))
                return
            if path == "/api/history":
                self._json(200, history_payload(self.root))
                return
            if path == "/api/config":
                payload = config_payload(self.root)
                payload["hosted"] = hosted_mode()
                self._json(200, payload)
                return
            if path == "/api/reviews":
                rating = _optional_int(_first(query, "rating"))
                page = _optional_int(_first(query, "page")) or 1
                self._json(
                    200,
                    list_reviews(
                        self.root,
                        theme=_first(query, "theme"),
                        rating=rating,
                        query=_first(query, "q"),
                        page=page,
                    ),
                )
                return
            if path == "/api/run":
                self._json(200, _snapshot_run())
                return
            if path == "/api/artifacts":
                self._json(200, artifacts_payload(self.root))
                return
            if path == "/api/artifacts.zip":
                self._send_artifact_zip()
                return
            if path.startswith("/api/artifacts/"):
                self._send_artifact(path[len("/api/artifacts/") :])
                return
            self._json(404, {"error": "not_found"})
        except WebDataError as exc:
            status = 409 if str(exc.reason).startswith("gate_not_passed") or exc.reason in {
                "artifacts_not_ready",
            } or str(exc.reason).startswith("artifact_missing") else 400
            if exc.reason == "artifact_unknown":
                status = 404
            self._json(status, {"error": exc.reason})
        except Exception as exc:  # pragma: no cover - defensive
            self._json(500, {"error": str(exc)})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if not self._authorize_operator(path, query):
                return
            body = self._read_json()
            if path == "/api/run":
                self._start_run(body)
                return
            if path == "/api/config":
                self._json(200, save_editable_config(self.root, body))
                return
            if path == "/api/quality":
                results = body.get("items") if isinstance(body.get("items"), dict) else body
                self._json(200, save_quality(self.root, results))
                return
            if path == "/api/delivery/prepare":
                payload, out = prepare_delivery(root=self.root, config=load_cfg(self.root))
                clear_job(self.root)
                self._json(
                    200,
                    {
                        "ok": True,
                        "step": payload.step,
                        "path": str(out),
                        "delivery": delivery_payload(self.root),
                    },
                )
                return
            if path == "/api/delivery/create-doc":
                job = request_create_doc(self.root)
                self._json(200, {"ok": True, "job": job, "delivery": delivery_payload(self.root)})
                return
            if path == "/api/delivery/create-draft":
                job = request_create_draft(self.root)
                self._json(200, {"ok": True, "job": job, "delivery": delivery_payload(self.root)})
                return
            if path == "/api/delivery/job/claim":
                self._json(200, claim_job(self.root))
                return
            if path == "/api/delivery/job/progress":
                job = save_job_progress(
                    self.root,
                    {
                        "doc_id": body.get("doc_id"),
                        "doc_url": body.get("doc_url"),
                        "draft_id": body.get("draft_id"),
                    },
                    warning=str(body.get("warning") or "") or None,
                )
                self._json(200, {"ok": True, "job": job})
                return
            if path == "/api/delivery/record-doc":
                payload, _ = record_doc(
                    doc_id=str(body.get("doc_id") or ""),
                    doc_url=str(body.get("doc_url") or ""),
                    root=self.root,
                    config=load_cfg(self.root),
                )
                complete_active_job(
                    self.root,
                    ACTION_CREATE_DOC,
                    {"doc_id": body.get("doc_id"), "doc_url": body.get("doc_url")},
                )
                self._json(200, {"ok": True, "step": payload.step, "delivery": delivery_payload(self.root)})
                return
            if path == "/api/delivery/record-doc-failed":
                reason = str(body.get("reason") or "docs_failed")
                record = record_doc_failed(reason=reason, root=self.root)
                fail_active_job(self.root, ACTION_CREATE_DOC, reason)
                self._json(200, {"ok": True, "run_record": record.to_dict(), "delivery": delivery_payload(self.root)})
                return
            if path == "/api/delivery/record-draft":
                record = record_draft(draft_id=str(body.get("draft_id") or ""), root=self.root)
                complete_active_job(self.root, ACTION_CREATE_DRAFT, {"draft_id": body.get("draft_id")})
                self._json(200, {"ok": True, "run_record": record.to_dict(), "delivery": delivery_payload(self.root)})
                return
            if path == "/api/delivery/record-draft-failed":
                reason = str(body.get("reason") or "gmail_failed")
                record = record_draft_failed(reason=reason, root=self.root)
                fail_active_job(self.root, ACTION_CREATE_DRAFT, reason)
                self._json(200, {"ok": True, "run_record": record.to_dict(), "delivery": delivery_payload(self.root)})
                return
            self._json(404, {"error": "not_found"})
        except WebDataError as exc:
            self._json(400, {"error": exc.reason})
        except DeliveryJobError as exc:
            self._json(409, {"error": exc.reason})
        except DeliverError as exc:
            self._json(409, {"error": exc.reason})
        except Exception as exc:  # pragma: no cover
            self._json(500, {"error": str(exc)})

    def _is_public_path(self, path: str) -> bool:
        if path in PUBLIC_PATHS:
            return True
        return path.startswith("/static/")

    def _presented_token(self, query: dict[str, list[str]]) -> Optional[str]:
        header = self.headers.get("Authorization") or ""
        if header.lower().startswith("bearer "):
            value = header[7:].strip()
            if value:
                return value
        header_token = (self.headers.get("X-Pulse-Operator-Token") or "").strip()
        if header_token:
            return header_token
        query_token = _first(query, "token")
        if query_token:
            return query_token
        raw_cookie = self.headers.get("Cookie")
        if raw_cookie:
            cookie = SimpleCookie()
            try:
                cookie.load(raw_cookie)
            except Exception:
                cookie = SimpleCookie()
            morsel = cookie.get(OPERATOR_COOKIE)
            if morsel is not None and morsel.value.strip():
                return unquote(morsel.value.strip())
        return None

    def _authorize_operator(self, path: str, query: dict[str, list[str]]) -> bool:
        if self._is_public_path(path) or not operator_lock_enabled():
            return True
        expected = os.environ.get("PULSE_OPERATOR_TOKEN", "").strip()
        presented = self._presented_token(query)
        if tokens_match(presented, expected):
            query_token = _first(query, "token")
            if query_token and path in {"/", "/index.html"}:
                clean = "/"
                self.send_response(302)
                self._set_operator_cookie(query_token)
                self.send_header("Location", clean)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return False
            if query_token:
                self._pending_cookie = query_token
            return True
        self._json(401, {"error": "unauthorized"})
        return False

    def _cookie_secure(self) -> bool:
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        return proto == "https"

    def _set_operator_cookie(self, token: str) -> None:
        parts = [
            f"{OPERATOR_COOKIE}={quote(token, safe='')}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
        ]
        if self._cookie_secure():
            parts.append("Secure")
        self.send_header("Set-Cookie", "; ".join(parts))

    def _start_run(self, body: dict[str, Any]) -> None:
        with _run_lock:
            if _run_state.get("status") == "running":
                self._json(409, {"error": "run_already_in_progress"})
                return
            started_at = _utc_now_iso()
            skip_fetch = bool(body.get("skip_fetch"))
            run_date = body.get("run_date") or None
            mode = body.get("mode") or "local"
            no_llm = bool(body.get("no_llm"))
            fetch_label = "reusing inbox export" if skip_fetch else "pulling fresh reviews"
            date_label = f", window end {run_date}" if run_date else ", window end today"
            _run_state.update(
                {
                    "status": "running",
                    "started_at": started_at,
                    "finished_at": None,
                    "message": f"Run started · {fetch_label}{date_label}",
                    "week": None,
                    "gate_result": None,
                    "failed_rules": [],
                    "skip_fetch": skip_fetch,
                    "run_date": run_date,
                    "mode": mode,
                    "no_llm": no_llm,
                    "llm_used": None,
                    "llm_prompt_tokens": None,
                    "llm_completion_tokens": None,
                    "llm_total_tokens": None,
                }
            )
        options = {
            "skip_fetch": skip_fetch,
            "no_llm": no_llm,
            "run_date": run_date,
            "mode": mode,
        }
        thread = threading.Thread(
            target=_execute_run,
            args=(options, self.root),
            daemon=True,
        )
        thread.start()
        self._json(202, _snapshot_run())

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            raise WebDataError("body_too_large")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        if not raw:
            return {}
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise WebDataError("json_object_required")
        return payload

    def _send_static(self, relative: str) -> None:
        candidate = (WEB_DIR / "static" / relative).resolve()
        static_root = (WEB_DIR / "static").resolve()
        if static_root not in candidate.parents and candidate != static_root:
            self._json(404, {"error": "not_found"})
            return
        if not candidate.is_file():
            self._json(404, {"error": "not_found"})
            return
        suffix = candidate.suffix.lower()
        types = {
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".ico": "image/x-icon",
        }
        self._send_file(candidate, types.get(suffix, "application/octet-stream"))

    def _send_file(self, path: Path, content_type: str) -> None:
        if not path.is_file():
            self._json(404, {"error": "not_found"})
            return
        data = path.read_bytes()
        self._send_bytes(200, data, content_type)

    def _send_artifact(self, name: str) -> None:
        path, filename, content_type = resolve_artifact(self.root, name)
        data = path.read_bytes()
        self._send_bytes(
            200,
            data,
            content_type,
            extra_headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    def _send_artifact_zip(self) -> None:
        data, filename = gated_artifact_bundle(self.root)
        self._send_bytes(
            200,
            data,
            "application/zip",
            extra_headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        *,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        pending = getattr(self, "_pending_cookie", None)
        if pending:
            self._set_operator_cookie(pending)
            self._pending_cookie = None
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, data, "application/json; charset=utf-8")


def _first(query: dict[str, list[str]], key: str) -> Optional[str]:
    values = query.get(key) or []
    if not values:
        return None
    value = values[0].strip()
    return value or None


def _optional_int(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    return int(value)


def build_server(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    project_root: Optional[Path] = None,
) -> ThreadingHTTPServer:
    root = project_root or _project_root()
    ensure_data_dirs(root)
    server = ThreadingHTTPServer((host, port), PulseHandler)
    server.project_root = root  # type: ignore[attr-defined]
    return server


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Groww weekly pulse — operator console.")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)
    try:
        port = listen_port(args.port)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    hosted = hosted_mode()
    if hosted:
        host = HOSTED_HOST
    else:
        requested = args.host or DEFAULT_HOST
        if requested not in {"127.0.0.1", "localhost"}:
            print("web console binds to localhost only", file=sys.stderr)
            return 1
        host = DEFAULT_HOST
    ensure_data_dirs(_project_root())
    server = build_server(host=host, port=port)
    display_host = "127.0.0.1" if host == HOSTED_HOST else host
    print(f"operator console: http://{display_host}:{port}/")
    print(f"stakeholder pulse: http://{display_host}:{port}/pulse")
    print(f"health: http://{display_host}:{port}/health")
    if hosted:
        print("hosted mode: bind 0.0.0.0; operator routes require PULSE_OPERATOR_TOKEN")
    warning = volume_store_warning(_project_root())
    if warning:
        print(warning, file=sys.stderr)
    print("mail is never sent from this console")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
