"""Local OpenCLAW endpoint.

JARVIS calls the agent in-process. This server is the same agent for anything
else on this machine. It listens on localhost only.
"""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from openclaw.agent import execute

HOST = "127.0.0.1"
PORT = 8765
_MAX_BODY = 1_000_000


class OpenCLAWCommandHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        print(f"[OpenCLAW] {self.address_string()} {fmt % args}")

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json(200, {"status": "ok", "service": "openclaw"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            self._json(415, {"status": "failed", "report": "expected application/json"})
            return
        if length <= 0 or length > _MAX_BODY:
            self._json(400, {"status": "failed", "report": "empty or oversized body"})
            return
        try:
            task = json.loads(self.rfile.read(length).decode("utf-8"))
        except json.JSONDecodeError:
            self._json(400, {"status": "failed", "report": "malformed JSON"})
            return
        if not isinstance(task, dict):
            self._json(422, {"status": "failed", "report": "JSON object required"})
            return
        report = execute(task)
        code = 200 if report.startswith("status=done") or report.startswith("status=unverified") else 422
        if report.startswith("status=ask"):
            code = 200
        self._json(code, {"status": report.split()[0].split("=", 1)[-1], "report": report})


def run_server(host: str = HOST, port: int = PORT) -> None:
    httpd = ThreadingHTTPServer((host, port), OpenCLAWCommandHandler)
    print(f"[OpenCLAW] listening on http://{host}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("[OpenCLAW] stopping")
        httpd.server_close()


if __name__ == "__main__":
    run_server()
