"""Opt-in loopback HTTP server wrapper for `LocalPaimonApi`."""
from __future__ import annotations

import json
import mimetypes
import os
import re
import socket
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from core.local_api import LocalPaimonApi


_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}
_PWA_DIR = Path(__file__).resolve().parent.parent / "ui" / "pwa"
_PWA_DIST_DIR = _PWA_DIR / "dist"
_STATIC_PWA_FILES = {
    "index.html",
    "assets/app.js",
    "assets/app.css",
    "app.js",
    "progress.js",
    "styles.css",
    "progress.css",
    "manifest.webmanifest",
    "sw.js",
    "icon.svg",
}
_MAX_BODY_BYTES = 1024 * 1024


class _RequestGuard:
    def __init__(self, api: LocalPaimonApi, limit: int, window_seconds: float):
        self.api = api
        self.limit = max(1, int(limit))
        self.window_seconds = max(1.0, float(window_seconds))
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()
        worker = api.worker
        ledger = getattr(worker, "ledger", None) or getattr(getattr(worker, "orchestrator", None), "ledger", None)
        self.audit_path = ledger.path.parent / "audit.jsonl" if ledger is not None else None

    def allow(self, peer: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[peer]
            while hits and now - hits[0] >= self.window_seconds:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True

    def audit(
        self,
        peer: str,
        method: str,
        route: str,
        status: int,
        *,
        auth_kind: str | None = None,
        token_id: str | None = None,
    ) -> None:
        if self.audit_path is None:
            return
        safe_peer = re.sub(r"pmn_[A-Za-z0-9_-]+", "[REDACTED]", str(peer or ""))
        safe_route = re.sub(r"pmn_[A-Za-z0-9_-]+", "[REDACTED]", str(route or ""))
        record: dict[str, object] = {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "peer": safe_peer,
            "method": method,
            "route": safe_route,
            "status": int(status),
        }
        if auth_kind in {"bootstrap", "device"}:
            record["auth"] = auth_kind
        if token_id:
            record["token_id"] = str(token_id)
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock, self.audit_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            # An audit write failure must fail closed for API requests.
            raise RuntimeError("audit log is unavailable")


def validate_loopback_bind(host: str) -> str:
    host = str(host or "").strip().lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError("local API server must bind to loopback")
    return host


def _request_peer(headers: dict, client_address) -> str:
    """Use trusted private-proxy identity for limits when a local proxy forwards it."""
    direct_peer = str(client_address[0] if client_address else "unknown")
    if direct_peer.lower() in _LOOPBACK_HOSTS:
        for key, value in headers.items():
            if str(key).lower() == "tailscale-user-login":
                tailscale_user = str(value or "").strip()
                if tailscale_user:
                    return f"tailscale:{tailscale_user[:256]}"
                break
        # Cloudflare sets CF-Connecting-IP itself and overwrites any client
        # copy, so it is the trustworthy peer identity behind the tunnel.
        # X-Forwarded-For is client-controlled at its first entry and must not
        # be used to scope rate limits through Cloudflare.
        for key, value in headers.items():
            if str(key).lower() == "cf-connecting-ip":
                cf_peer = str(value or "").strip()
                if cf_peer:
                    return f"cloudflare:{cf_peer[:256]}"
                break
        for key, value in headers.items():
            if str(key).lower() == "x-forwarded-for":
                forwarded_peer = str(value or "").split(",")[0].strip()
                if forwarded_peer:
                    return f"proxy:{forwarded_peer[:256]}"
                break
    return direct_peer


def make_handler(api: LocalPaimonApi, guard: _RequestGuard | None = None):
    class LocalPaimonRequestHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
            self._dispatch()

        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler API
            self._dispatch()

        def do_DELETE(self):  # noqa: N802 - BaseHTTPRequestHandler API
            self._dispatch()

        def do_OPTIONS(self):  # noqa: N802 - allowlisted CORS preflight only
            parsed = urlsplit(self.path)
            if not parsed.path.startswith("/api/"):
                self.send_error(405)
                return
            origin = self._allowed_origin()
            if not origin:
                self.send_error(405)
                return
            self.send_response(204)
            self._security_headers("application/json; charset=utf-8", cors_origin=origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _allowed_origin(self) -> str | None:
            raw_origin = ""
            for key, value in self.headers.items():
                if str(key).lower() == "origin":
                    raw_origin = str(value or "").strip().rstrip("/")
                    break
            if not raw_origin:
                return None
            realm = api.realm_config or getattr(getattr(api.worker, "config", None), "realm", None)
            allowed = getattr(realm, "allowed_origins", ()) or ()
            for candidate in allowed:
                if str(candidate or "").strip().rstrip("/") == raw_origin:
                    return raw_origin
            return None

        def _dispatch(self):
            parsed = urlsplit(self.path)
            route = parsed.path
            asset_name = "index.html" if route in ("/", "/index.html") else route.lstrip("/")
            if self.command == "GET" and asset_name in _STATIC_PWA_FILES:
                if not _pwa_enabled(api):
                    self._send_json(404, b'{"error":"PWA is disabled for this realm"}')
                    return
                self._serve_asset(asset_name)
                return
            if not route.startswith("/api/"):
                self._send_json(404, b'{"error":"not found"}')
                return
            cors_origin = self._allowed_origin()
            peer = _request_peer(dict(self.headers), self.client_address)
            if guard is not None and not guard.allow(peer):
                self._send_json(429, b'{"error":"rate limit exceeded"}', retry_after="60", cors_origin=cors_origin)
                try:
                    guard.audit(peer, self.command, "/api/rate-limited", 429)
                except RuntimeError:
                    pass
                return
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                self._send_json(400, b'{"error":"invalid content length"}', cors_origin=cors_origin)
                return
            if length < 0 or length > _MAX_BODY_BYTES:
                self._send_json(413, b'{"error":"request body too large"}', cors_origin=cors_origin)
                return
            body = self.rfile.read(length) if length else b""
            api_path = route[4:] or "/"
            if parsed.query:
                api_path = f"{api_path}?{parsed.query}"
            try:
                if guard is not None:
                    guard.audit(peer, self.command, self._audit_route(api_path), 0)
                response = api.handle(self.command, api_path, dict(self.headers), body)
                status = response.status
                payload = response.to_json().encode("utf-8")
                if guard is not None:
                    try:
                        guard.audit(
                            peer,
                            self.command,
                            self._audit_route(api_path),
                            status,
                            auth_kind=response.auth_kind,
                            token_id=response.token_id,
                        )
                    except RuntimeError:
                        pass
            except RuntimeError:
                status, payload = 503, b'{"error":"audit log unavailable"}'
            self._send_json(status, payload, cors_origin=cors_origin)

        @staticmethod
        def _audit_route(path: str) -> str:
            parts = [part for part in urlsplit(path).path.split("/") if part]
            return "/api/" + (parts[0] if parts else "")

        def _serve_asset(self, filename: str):
            if filename not in _STATIC_PWA_FILES:
                self._send_json(404, b'{"error":"not found"}')
                return
            try:
                if filename == "manifest.webmanifest":
                    payload = _realm_manifest(api)
                elif filename == "icon.svg":
                    payload = _realm_icon(api)
                elif filename in {"index.html", "assets/app.js", "assets/app.css"} and (_PWA_DIST_DIR / filename).is_file():
                    payload = (_PWA_DIST_DIR / filename).read_bytes()
                else:
                    payload = (_PWA_DIR / filename).read_bytes()
            except OSError:
                self._send_json(404, b'{"error":"PWA asset not found"}')
                return
            content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            if filename == "manifest.webmanifest":
                content_type = "application/manifest+json"
            elif filename.endswith(".js"):
                content_type = "application/javascript; charset=utf-8"
            elif filename.endswith(".css"):
                content_type = "text/css; charset=utf-8"
            self.send_response(200)
            self._security_headers(content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(payload)

        def _send_json(self, status: int, payload: bytes, retry_after: str | None = None, cors_origin: str | None = None):
            self.send_response(status)
            self._security_headers("application/json; charset=utf-8", cors_origin=cors_origin)
            self.send_header("Cache-Control", "no-store")
            if retry_after:
                self.send_header("Retry-After", retry_after)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _security_headers(self, content_type: str, cors_origin: str | None = None):
            self.send_header("Content-Type", content_type)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", _build_csp(api))
            if cors_origin:
                self.send_header("Access-Control-Allow-Origin", cors_origin)
                self.send_header("Vary", "Origin")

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


class _ExclusiveLoopbackHTTPServer(ThreadingHTTPServer):
    """Fail fast on Windows if another server already owns the port."""

    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def create_local_server(
    api: LocalPaimonApi,
    host: str = "127.0.0.1",
    port: int = 0,
    *,
    rate_limit: int = 60,
    rate_window_seconds: float = 60,
) -> ThreadingHTTPServer:
    """Create, but do not start, an opt-in loopback API and same-origin PWA server."""
    host = validate_loopback_bind(host)
    guard = _RequestGuard(api, rate_limit, rate_window_seconds)
    server = _ExclusiveLoopbackHTTPServer((host, int(port)), make_handler(api, guard))
    server.daemon_threads = True
    return server


def _build_csp(api: LocalPaimonApi) -> str:
    # Multi-realm PWA shell (Option B & Option S) needs to fetch paired realm
    # APIs over HTTPS (and loopback HTTP during local dev) while keeping
    # scripts, styles, frames, and workers locked down to 'self'.
    realm = api.realm_config or getattr(getattr(api.worker, "config", None), "realm", None)
    connect_sources = ["'self'"]
    for link in getattr(realm, "links", ()) or ():
        parsed = urlsplit(str(getattr(link, "url", "") or ""))
        if parsed.scheme and parsed.netloc:
            origin = f"{parsed.scheme}://{parsed.netloc}"
            if origin not in connect_sources:
                connect_sources.append(origin)
    if getattr(realm, "pwa_enabled", False):
        for scheme in ("https:", "http://127.0.0.1:*", "http://localhost:*"):
            if scheme not in connect_sources:
                connect_sources.append(scheme)
    return (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self'; "
        f"connect-src {' '.join(connect_sources)}; "
        "img-src 'self' data:; "
        "manifest-src 'self'; "
        "worker-src 'self'"
    )


def _pwa_enabled(api: LocalPaimonApi) -> bool:
    realm = api.realm_config or getattr(getattr(api.worker, "config", None), "realm", None)
    return bool(getattr(realm, "pwa_enabled", False) and getattr(realm, "token_auth_enabled", True))


def _realm_settings(api: LocalPaimonApi) -> tuple[str, str, str]:
    realm = api.realm_config or getattr(getattr(api.worker, "config", None), "realm", None)
    name = str(getattr(realm, "name", None) or getattr(api.worker, "default_realm", "personal"))
    label = str(getattr(realm, "label", None) or name)
    defaults = {"office": "#b3261e", "personal": "#1f5fbf"}
    color = str(getattr(realm, "color", None) or defaults.get(name.lower(), "#5b5f66"))
    if re.fullmatch(r"#[0-9a-fA-F]{6}", color) is None:
        color = defaults.get(name.lower(), "#5b5f66")
    return name, label, color


def _realm_manifest(api: LocalPaimonApi) -> bytes:
    _name, label, color = _realm_settings(api)
    manifest = {
        "name": f"Paimon · {label}",
        "short_name": f"Paimon · {label}",
        "description": "Private phone interface for your Paimon realm",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#101820",
        "theme_color": color,
        "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any maskable"}],
    }
    return json.dumps(manifest, ensure_ascii=False).encode("utf-8")


def _realm_icon(api: LocalPaimonApi) -> bytes:
    _name, _label, color = _realm_settings(api)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 192">'
        f'<rect width="192" height="192" rx="48" fill="{color}"/>'
        '<path d="M52 148V44h48c28 0 44 15 44 39s-16 39-44 39H78v26zm26-49h21c13 0 20-5 20-16s-7-16-20-16H78z" fill="#10231e"/>'
        '</svg>'
    ).encode("utf-8")
