"""Delivery worker process.

Polls the pulse desk for Create Doc / Create draft jobs, calls the Google
connector, and records the ids. Mail is never sent. Secrets stay in the
environment, never in git.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import urlparse

from worker.mcp_client import McpClient, McpError
from worker.pulse_client import PulseClient, PulseError
from worker.run_job import run_claimed_job

DEFAULT_POLL_SECONDS = 5


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def listen_port() -> int:
    raw = _env("PORT") or "8780"
    try:
        port = int(raw)
    except ValueError as exc:
        raise ValueError(f"invalid_port:{raw}") from exc
    if port <= 0 or port > 65535:
        raise ValueError(f"invalid_port:{raw}")
    return port


def worker_ready() -> tuple[bool, str]:
    missing = [
        name
        for name in ("PULSE_BASE_URL", "PULSE_MCP_URL", "PULSE_MCP_BEARER")
        if not _env(name)
    ]
    if missing:
        return False, "missing:" + ",".join(missing)
    return True, "ok"


def poll_once(pulse: PulseClient, mcp: McpClient) -> Optional[str]:
    snapshot = pulse.snapshot()
    job = snapshot.get("job") if isinstance(snapshot.get("job"), dict) else None
    if not job or job.get("status") not in {"pending", "running"}:
        return None
    claimed = pulse.claim()
    run_claimed_job(claimed, pulse, mcp)
    action = (claimed.get("job") or {}).get("action")
    return str(action or "job")


def poll_loop(stop: threading.Event) -> None:
    interval = DEFAULT_POLL_SECONDS
    raw = _env("PULSE_WORKER_POLL_SECONDS")
    if raw:
        try:
            interval = max(1, int(raw))
        except ValueError:
            interval = DEFAULT_POLL_SECONDS
    while not stop.is_set():
        ready, _reason = worker_ready()
        if not ready:
            stop.wait(interval)
            continue
        pulse = PulseClient(_env("PULSE_BASE_URL"), _env("PULSE_OPERATOR_TOKEN"))
        mcp = McpClient(_env("PULSE_MCP_URL"), _env("PULSE_MCP_BEARER"))
        try:
            done = poll_once(pulse, mcp)
            if done:
                sys.stderr.write(f"delivery worker finished {done}\n")
        except (McpError, PulseError) as exc:
            sys.stderr.write(f"delivery worker: {getattr(exc, 'reason', exc)}\n")
        except Exception:
            sys.stderr.write("delivery worker: job_crashed\n")
        stop.wait(interval)


class WorkerHandler(BaseHTTPRequestHandler):
    server_version = "GrowwPulseWorker/0.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path != "/health":
            self._json(404, {"error": "not_found"})
            return
        ready, reason = worker_ready()
        self._json(200, {"ok": True, "status": "ok" if ready else "waiting", "ready": ready, "reason": reason})

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def main() -> int:
    try:
        port = listen_port()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    stop = threading.Event()
    thread = threading.Thread(target=poll_loop, args=(stop,), daemon=True)
    thread.start()
    server = ThreadingHTTPServer(("0.0.0.0", port), WorkerHandler)
    print(f"delivery worker health: http://0.0.0.0:{port}/health")
    print("mail is never sent from this worker")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        stop.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
