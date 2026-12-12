"""Explicitly insecure LAN HTTP reverse proxy for short local testing only.

Paimon itself remains loopback-only. This separate, opt-in test proxy exposes
plain HTTP on one private LAN address and forwards to the loopback PWA. It is
not private transport, does not provide TLS, and must not be used for secrets,
office realms, production, or untrusted networks.
"""
from __future__ import annotations

import argparse
import ipaddress
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "content-length",
}
_MAX_BODY_BYTES = 1024 * 1024


def _loopback_url(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme != "http":
        raise ValueError("insecure test target must use http")
    host = (parsed.hostname or "").lower()
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("insecure test proxy may forward only to a loopback Paimon listener")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("target must not contain credentials, query, or fragment")
    return value.rstrip("/")


def _private_listen_host(value: str) -> str:
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError as exc:
        raise ValueError("listen host must be a numeric private LAN IP address") from exc
    if address.is_unspecified or not (address.is_private or address.is_link_local):
        raise ValueError("insecure test proxy may bind only to a private/link-local LAN address")
    if address.is_loopback:
        raise ValueError("use Paimon directly on loopback; choose a LAN address for phone testing")
    return str(address)


def make_insecure_test_server(listen_host: str, listen_port: int, target: str) -> ThreadingHTTPServer:
    listen_host = _private_listen_host(listen_host)
    target = _loopback_url(target)
    target_parts = urlsplit(target)

    class InsecureTestProxy(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):  # noqa: N802
            self._proxy()

        def do_POST(self):  # noqa: N802
            self._proxy()

        def do_PUT(self):  # noqa: N802
            self._proxy()

        def do_PATCH(self):  # noqa: N802
            self._proxy()

        def do_DELETE(self):  # noqa: N802
            self._proxy()

        def do_OPTIONS(self):  # noqa: N802
            self._proxy()

        def _send(self, status: int, payload: bytes, content_type: str = "text/plain; charset=utf-8") -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)

        def _proxy(self) -> None:
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                self._send(400, b"invalid content length")
                return
            if length < 0 or length > _MAX_BODY_BYTES:
                self._send(413, b"request body too large")
                return
            body = self.rfile.read(length) if length else None

            headers = {
                key: value for key, value in self.headers.items()
                if key.lower() not in _HOP_BY_HOP
                and key.lower() not in {"host", "x-forwarded-for", "x-real-ip", "tailscale-user-login"}
            }
            headers["Host"] = target_parts.netloc
            headers["X-Forwarded-For"] = self.client_address[0] if self.client_address else "unknown"
            incoming = urlsplit(self.path)
            forward_path = incoming.path or "/"
            if not forward_path.startswith("/"):
                forward_path = "/" + forward_path
            if incoming.query:
                forward_path += "?" + incoming.query
            # Do not let an insecure caller forge application authentication;
            # the existing Authorization header is intentionally forwarded.
            request = urllib.request.Request(
                target + forward_path,
                data=body,
                headers=headers,
                method=self.command,
            )
            try:
                with urllib.request.urlopen(request, timeout=600) as response:
                    payload = response.read()
                    status = response.status
                    response_headers = response.headers
            except urllib.error.HTTPError as exc:
                payload = exc.read()
                status = exc.code
                response_headers = exc.headers
            except (OSError, urllib.error.URLError) as exc:
                self._send(502, f"Paimon loopback server unavailable: {exc}".encode("utf-8"))
                return

            self.send_response(status)
            for key, value in response_headers.items():
                if key.lower() in _HOP_BY_HOP or key.lower() in {"server", "date", "connection", "transfer-encoding", "cache-control"}:
                    continue
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, _format, *args):  # noqa: A002
            # Do not log URLs, headers, tokens, bodies, or responses.
            return

    server = ThreadingHTTPServer((listen_host, int(listen_port)), InsecureTestProxy)
    server.daemon_threads = True
    return server


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Explicitly insecure LAN HTTP test proxy for Paimon")
    parser.add_argument("--listen-host", required=True, help="Private LAN IPv4/IPv6 address on this PC")
    parser.add_argument("--listen-port", type=int, default=8766)
    parser.add_argument("--target", default="http://127.0.0.1:8765")
    parser.add_argument(
        "--i-understand-insecure-testing",
        action="store_true",
        help="Required acknowledgement: no TLS; token/task data can be read or changed on this LAN",
    )
    args = parser.parse_args(argv)
    if not args.i_understand_insecure_testing:
        parser.error("--i-understand-insecure-testing is required; use private HTTPS transport for real phone access")
    if not 1 <= args.listen_port <= 65535:
        parser.error("listen port must be between 1 and 65535")

    server = make_insecure_test_server(args.listen_host, args.listen_port, args.target)
    print("!!! INSECURE TEST ONLY: plain HTTP; no TLS; no PWA service-worker/install security !!!")
    print("Only use a trusted private test network and a scratch realm; stop the proxy after testing.")
    print(f"Phone test URL (not private/secure transport): http://{args.listen_host}:{args.listen_port}/")
    print("Enter only a throwaway test token; do not reuse provider keys or sensitive realm data.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
