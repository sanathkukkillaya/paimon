"""Opt-in loopback HTTP server wrapper for `LocalPaimonApi`."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from core.local_api import LocalPaimonApi


_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def validate_loopback_bind(host: str) -> str:
    host = str(host or "").strip().lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError("local API server must bind to loopback")
    return host


def make_handler(api: LocalPaimonApi):
    class LocalPaimonRequestHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
            self._dispatch()

        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler API
            self._dispatch()

        def _dispatch(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length) if length else b""
            status, payload = dispatch_http(api, self.command, self.path, dict(self.headers), body)

            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, _format, *args):  # noqa: A002 - BaseHTTPRequestHandler API
            return

    return LocalPaimonRequestHandler


def dispatch_http(
    api: LocalPaimonApi,
    method: str,
    path: str,
    headers: dict | None = None,
    body: str | bytes = b"",
) -> tuple[int, bytes]:
    """Dispatch one HTTP-shaped request without opening a socket."""
    response = api.handle(method, path, headers or {}, body)
    return response.status, response.to_json().encode("utf-8")


def create_local_server(api: LocalPaimonApi, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    """Create, but do not start, an opt-in loopback HTTP server."""
    host = validate_loopback_bind(host)
    return ThreadingHTTPServer((host, int(port)), make_handler(api))
