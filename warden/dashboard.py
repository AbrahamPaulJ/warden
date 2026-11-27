"""Live monitoring: a local web page that streams the current run's trace (step, tool calls, policy decisions,
cost) and has a STOP button wired to the kill switch. Standard library only; binds to 127.0.0.1."""
from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .killswitch import clear_stop, read_stop, request_stop
from .trace import read_trace

STATIC = Path(__file__).parent / "static"


def _latest(traces: Path) -> str:
    p = traces / "LATEST"
    return p.read_text(encoding="utf-8").strip() if p.exists() else ""


def _runs(traces: Path, limit: int = 25) -> list[dict]:
    out = []
    for f in sorted(traces.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
        try:
            recs = read_trace(f)
        except (OSError, json.JSONDecodeError):
            continue
        start = next((r for r in recs if r["kind"] == "run.start"), {})
        end = next((r for r in reversed(recs) if r["kind"] == "run.end"), None)
        out.append({"run": f.stem, "event": start.get("summary", ""), "outcome": end.get("outcome") if end else "running",
                    "summary": (end or {}).get("summary", ""), "cost_usd": recs[-1].get("cost_usd", 0) if recs else 0,
                    "records": len(recs)})
    return out


def serve(settings, port: int = 8765) -> int:
    traces = settings.traces
    traces.mkdir(parents=True, exist_ok=True)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path in ("/", "/index.html"):
                body = (STATIC / "dashboard.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif u.path == "/api/status":
                self._json({"stop": read_stop(settings.stop_file), "latest": _latest(traces), "mode": settings.mode,
                            "provider": settings.provider})
            elif u.path == "/api/runs":
                self._json(_runs(traces))
            elif u.path == "/api/stream":
                self._stream(parse_qs(u.query).get("run", ["latest"])[0])
            else:
                self.send_error(404)

        def do_POST(self):
            u = urlparse(self.path)
            if self.headers.get("X-Warden") != "1":       # blocks cross-site form posts
                return self._json({"error": "missing X-Warden header"}, 403)
            if u.path == "/api/stop":
                request_stop(settings.stop_file, "STOP button on the dashboard", by="dashboard")
                self._json({"stopped": True})
            elif u.path == "/api/resume":
                self._json({"cleared": clear_stop(settings.stop_file)})
            else:
                self.send_error(404)

        def _stream(self, run: str):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            follow_latest = run == "latest"
            current = _latest(traces) if follow_latest else run
            pos = 0
            last_ping = time.monotonic()
            try:
                while True:
                    if follow_latest:
                        newest = _latest(traces)
                        if newest and newest != current:
                            current, pos = newest, 0
                            self.wfile.write(f"event: newrun\ndata: {json.dumps(current)}\n\n".encode())
                    path = traces / f"{current}.jsonl"
                    if current and path.exists():
                        with path.open("rb") as fh:
                            fh.seek(pos)
                            chunk = fh.read()
                        end = chunk.rfind(b"\n")          # only whole lines; a half-written one waits
                        if end >= 0:
                            pos += end + 1
                            for line in chunk[:end].splitlines():
                                if line.strip():
                                    self.wfile.write(b"data: " + line.strip() + b"\n\n")
                    if time.monotonic() - last_ping > 10:
                        self.wfile.write(b": ping\n\n")
                        last_ping = time.monotonic()
                    self.wfile.flush()
                    time.sleep(0.25)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Warden dashboard: http://127.0.0.1:{port}  (Ctrl+C to quit)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
