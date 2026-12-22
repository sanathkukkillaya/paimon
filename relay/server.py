"""Stateless Northflank Cloud Relay service for PAIMON.

Serves the static PWA shell and forwards `/r/<realmId>/api/...` HTTP requests
over persistent outbound `wss://` WebSocket connections opened by each local
PC's `pwa_server.py`. Zero memory, LLM keys, or device tokens live on the relay.
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import mimetypes
import os
import re
import signal
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Mapping
from urllib.parse import urlsplit
from uuid import uuid4

from relay.ws import (
    WebSocketClosed,
    WebSocketConnection,
    WebSocketError,
    compute_accept_key,
    is_websocket_upgrade,
)

LOGGER = logging.getLogger("paimon.relay")

_REALM_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_API_ROUTE_RE = re.compile(r"^/r/([a-z0-9][a-z0-9_-]*)/api(?:/(.*))?$", re.IGNORECASE)
_REALM_SHELL_RE = re.compile(r"^/r/([a-z0-9][a-z0-9_-]*)/?$", re.IGNORECASE)
_WS_AGENT_RE = re.compile(r"^/ws/agent/([a-z0-9][a-z0-9_-]*)$", re.IGNORECASE)

_MAX_HEADER_BYTES = 64 * 1024
_MAX_BODY_BYTES = 1024 * 1024

_STATIC_PWA_FILES = frozenset({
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
})

_HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-extensions",
    "sec-websocket-protocol",
    "sec-websocket-accept",
})

RELAY_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "connect-src 'self' https: http://127.0.0.1:* http://localhost:*; "
    "img-src 'self' data:; "
    "manifest-src 'self'; "
    "worker-src 'self'"
)


def load_realm_secrets(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Load realm->secret mappings from RELAY_REALM_SECRETS and RELAY_SECRET_<REALM>."""
    source = os.environ if env is None else env
    secrets: dict[str, str] = {}

    raw_multi = str(source.get("RELAY_REALM_SECRETS") or "").strip()
    if raw_multi:
        if raw_multi.startswith("{"):
            parsed = json.loads(raw_multi)
            if not isinstance(parsed, dict):
                raise ValueError("RELAY_REALM_SECRETS JSON must be an object")
            for k, v in parsed.items():
                realm = str(k or "").strip().lower()
                secret = str(v or "").strip()
                if not _REALM_RE.fullmatch(realm):
                    raise ValueError(f"Invalid realm name in RELAY_REALM_SECRETS: {k!r}")
                if secret:
                    secrets[realm] = secret
        else:
            for item in re.split(r"[;,]", raw_multi):
                entry = item.strip()
                if not entry:
                    continue
                if "=" not in entry:
                    raise ValueError("RELAY_REALM_SECRETS entries must use realm=secret")
                k, v = entry.split("=", 1)
                realm = k.strip().lower()
                secret = v.strip()
                if not _REALM_RE.fullmatch(realm):
                    raise ValueError(f"Invalid realm name in RELAY_REALM_SECRETS: {k!r}")
                if secret:
                    secrets[realm] = secret

    prefix = "RELAY_SECRET_"
    for key, val in source.items():
        key_str = str(key or "").strip()
        if not key_str.upper().startswith(prefix):
            continue
        realm_raw = key_str[len(prefix):].strip().lower()
        secret = str(val or "").strip()
        if not realm_raw or not secret:
            continue
        if not _REALM_RE.fullmatch(realm_raw):
            raise ValueError(f"Invalid realm name in env var {key_str!r}")
        secrets[realm_raw] = secret
        if "_" in realm_raw:
            secrets.setdefault(realm_raw.replace("_", "-"), secret)

    return secrets


def parse_relay_allowed_origins(raw: str | None) -> tuple[str, ...]:
    text = str(raw or "").strip()
    if not text:
        return ()
    origins: list[str] = []
    for part in re.split(r"[,;]", text):
        item = part.strip().rstrip("/").lower()
        if not item or item == "*":
            continue
        parsed = urlsplit(item)
        if parsed.scheme in {"https", "http"} and parsed.netloc:
            origins.append(f"{parsed.scheme}://{parsed.netloc}")
    return tuple(dict.fromkeys(origins))


@dataclass
class AgentSession:
    realm_id: str
    ws: WebSocketConnection
    connected_at: float = field(default_factory=time.monotonic)
    pending: dict[str, asyncio.Future] = field(default_factory=dict)

    def fail_all(self, exc: Exception) -> None:
        for fut in list(self.pending.values()):
            if not fut.done():
                fut.set_exception(exc)
        self.pending.clear()


class _AgentDisconnectedError(Exception):
    """Raised when an active realm WebSocket closes mid-request."""


class _BodyTooLargeError(Exception):
    """Raised when an HTTP request body exceeds _MAX_BODY_BYTES."""


class _InvalidHttpRequestError(Exception):
    """Raised on malformed HTTP framing."""


class RelayServer:
    """Asyncio HTTP + WebSocket relay server."""

    def __init__(
        self,
        *,
        host: str = "0.0.0.0",
        port: int = 8080,
        pwa_dir: str | Path | None = None,
        realm_secrets: Mapping[str, str] | None = None,
        allowed_origins: tuple[str, ...] = (),
        request_timeout: float = 60.0,
        ping_interval: float = 25.0,
        pong_timeout: float = 60.0,
        max_body_bytes: int = _MAX_BODY_BYTES,
    ):
        self.host = str(host or "0.0.0.0")
        self.port = int(port)
        default_pwa_dir = Path(__file__).resolve().parent.parent / "ui" / "pwa"
        self.pwa_dir = Path(pwa_dir) if pwa_dir is not None else default_pwa_dir
        self.pwa_dist_dir = self.pwa_dir / "dist"
        self.realm_secrets: dict[str, str] = {
            str(k).strip().lower(): str(v).strip()
            for k, v in (realm_secrets or {}).items()
            if str(k).strip() and str(v).strip()
        }
        self.allowed_origins = tuple(allowed_origins)
        self.request_timeout = max(0.05, float(request_timeout))
        self.ping_interval = max(0.05, float(ping_interval))
        self.pong_timeout = max(0.1, float(pong_timeout))
        self.max_body_bytes = max(1024, int(max_body_bytes))

        self._agents: dict[str, AgentSession] = {}
        self._server: asyncio.AbstractServer | None = None

    @property
    def bound_port(self) -> int:
        if self._server and self._server.sockets:
            return int(self._server.sockets[0].getsockname()[1])
        return self.port

    def online_realms(self) -> list[str]:
        return sorted(self._agents.keys())

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)

    async def stop(self) -> None:
        for session in list(self._agents.values()):
            session.fail_all(_AgentDisconnectedError("relay shutting down"))
            await session.ws.close(1001, "relay shutting down")
        self._agents.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def serve_forever(self) -> None:
        if self._server is None:
            await self.start()
        assert self._server is not None
        async with self._server:
            await self._server.serve_forever()

    def _lookup_secret(self, realm_id: str) -> str | None:
        secret = self.realm_secrets.get(realm_id)
        if secret:
            return secret
        alt = realm_id.replace("-", "_")
        return self.realm_secrets.get(alt)

    def _authorize_agent(self, realm_id: str, headers: Mapping[str, str]) -> bool:
        expected = self._lookup_secret(realm_id)
        if not expected:
            return False
        raw_auth = ""
        for k, v in headers.items():
            if k.lower() == "authorization":
                raw_auth = v.strip()
                break
        if not raw_auth.startswith("Bearer "):
            return False
        presented = raw_auth[7:].strip()
        if not presented:
            return False
        return hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))

    def _allowed_origin(self, headers: Mapping[str, str]) -> str | None:
        if not self.allowed_origins:
            return None
        raw_origin = ""
        for k, v in headers.items():
            if k.lower() == "origin":
                raw_origin = v.strip().rstrip("/").lower()
                break
        if raw_origin and raw_origin in self.allowed_origins:
            return raw_origin
        return None

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        keep_alive = True
        try:
            while keep_alive and not writer.is_closing():
                try:
                    req = await self._read_http_request(reader, writer)
                except _BodyTooLargeError:
                    await self._send_json(writer, 413, {"error": "request body too large"}, close=True)
                    return
                except _InvalidHttpRequestError as exc:
                    await self._send_json(writer, 400, {"error": str(exc)}, close=True)
                    return
                except (asyncio.IncompleteReadError, ConnectionError, OSError):
                    return

                if req is None:
                    return

                method, target, version, headers_list, body = req
                headers_lower: dict[str, str] = {}
                for k, v in headers_list:
                    lk = k.lower()
                    if lk in headers_lower and lk not in {"authorization", "content-type", "content-length"}:
                        headers_lower[lk] = f"{headers_lower[lk]}, {v}"
                    else:
                        headers_lower[lk] = v

                conn_tokens = {tok.strip().lower() for tok in headers_lower.get("connection", "").split(",") if tok.strip()}
                if version == "HTTP/1.0":
                    keep_alive = "keep-alive" in conn_tokens
                else:
                    keep_alive = "close" not in conn_tokens

                parsed = urlsplit(target)
                route = parsed.path

                # Outbound PC WebSocket endpoint: /ws/agent/<realmId>
                ws_match = _WS_AGENT_RE.fullmatch(route)
                if ws_match is not None:
                    realm_id = ws_match.group(1).lower()
                    if not self._authorize_agent(realm_id, headers_lower):
                        await self._send_json(writer, 401, {"error": "unauthorized"}, close=True)
                        return
                    if not is_websocket_upgrade(headers_lower):
                        await self._send_json(
                            writer,
                            426,
                            {"error": "websocket upgrade required"},
                            extra_headers={"Upgrade": "websocket"},
                            close=True,
                        )
                        return
                    accept_key = compute_accept_key(headers_lower["sec-websocket-key"])
                    handshake = (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept_key}\r\n"
                        "\r\n"
                    ).encode("ascii")
                    writer.write(handshake)
                    await writer.drain()
                    await self._run_agent_ws(realm_id, reader, writer)
                    return

                # Health check
                if method in {"GET", "HEAD"} and route == "/healthz":
                    await self._send_json(
                        writer,
                        200,
                        {"ok": True, "online_count": len(self._agents)},
                        head_only=(method == "HEAD"),
                        close=not keep_alive,
                    )
                    continue

                # Relayed API proxy: /r/<realmId>/api/<path>
                api_match = _API_ROUTE_RE.fullmatch(route)
                if api_match is not None:
                    realm_id = api_match.group(1).lower()
                    subpath = api_match.group(2) or ""
                    cors_origin = self._allowed_origin(headers_lower)
                    if method == "OPTIONS":
                        if cors_origin:
                            await self._send_raw(
                                writer,
                                204,
                                b"",
                                content_type="application/json; charset=utf-8",
                                cache_control="no-store",
                                cors_origin=cors_origin,
                                extra_headers={
                                    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
                                    "Access-Control-Allow-Headers": "Authorization, Content-Type",
                                    "Access-Control-Max-Age": "600",
                                },
                                close=not keep_alive,
                            )
                        else:
                            await self._send_json(writer, 405, {"error": "method not allowed"}, close=not keep_alive)
                        continue
                    if method not in {"GET", "POST", "DELETE"}:
                        await self._send_json(
                            writer,
                            405,
                            {"error": "method not allowed"},
                            cors_origin=cors_origin,
                            close=not keep_alive,
                        )
                        continue

                    api_path = f"/{subpath}" if subpath else "/"
                    if parsed.query:
                        api_path = f"{api_path}?{parsed.query}"
                    await self._proxy_api_request(
                        writer,
                        realm_id=realm_id,
                        method=method,
                        api_path=api_path,
                        headers_list=headers_list,
                        body=body,
                        cors_origin=cors_origin,
                        close=not keep_alive,
                    )
                    continue

                # Static PWA shell assets
                if method in {"GET", "HEAD"}:
                    if _REALM_SHELL_RE.fullmatch(route) is not None:
                        await self._serve_static_asset(
                            writer,
                            "index.html",
                            head_only=(method == "HEAD"),
                            close=not keep_alive,
                        )
                        continue
                    asset_name = "index.html" if route in {"/", "/index.html"} else route.lstrip("/")
                    if asset_name in _STATIC_PWA_FILES:
                        await self._serve_static_asset(
                            writer,
                            asset_name,
                            head_only=(method == "HEAD"),
                            close=not keep_alive,
                        )
                        continue

                await self._send_json(writer, 404, {"error": "not found"}, close=not keep_alive)
        except (ConnectionError, OSError):
            pass
        except Exception:  # noqa: BLE001
            LOGGER.exception("Unhandled relay connection error")
        finally:
            if not writer.is_closing():
                try:
                    writer.close()
                    await writer.wait_closed()
                except OSError:
                    pass

    async def _read_http_request(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> tuple[str, str, str, list[tuple[str, str]], bytes] | None:
        try:
            raw_head = await reader.readuntil(b"\r\n\r\n")
        except asyncio.IncompleteReadError as exc:
            if not exc.partial:
                return None
            raise
        except asyncio.LimitOverrunError as exc:
            raise _InvalidHttpRequestError("request headers too large") from exc

        if len(raw_head) > _MAX_HEADER_BYTES:
            raise _InvalidHttpRequestError("request headers too large")

        head_text = raw_head[:-4].decode("latin-1")
        lines = head_text.split("\r\n")
        if not lines or not lines[0].strip():
            raise _InvalidHttpRequestError("empty request line")
        parts = lines[0].split(" ")
        if len(parts) != 3:
            raise _InvalidHttpRequestError("malformed HTTP request line")
        method, target, version = parts[0].upper(), parts[1], parts[2].upper()
        if not version.startswith("HTTP/1."):
            raise _InvalidHttpRequestError("unsupported HTTP version")

        headers_list: list[tuple[str, str]] = []
        headers_lower: dict[str, str] = {}
        for line in lines[1:]:
            if ":" not in line:
                raise _InvalidHttpRequestError("malformed HTTP header")
            name, val = line.split(":", 1)
            clean_name = name.strip()
            clean_val = val.strip()
            if not clean_name:
                raise _InvalidHttpRequestError("empty header name")
            headers_list.append((clean_name, clean_val))
            headers_lower[clean_name.lower()] = clean_val

        expect = headers_lower.get("expect", "").lower()
        transfer_encoding = headers_lower.get("transfer-encoding", "").lower()

        if "chunked" in transfer_encoding:
            if expect == "100-continue":
                writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                await writer.drain()
            body = await self._read_chunked_body(reader)
            return method, target, version, headers_list, body

        raw_cl = headers_lower.get("content-length")
        if raw_cl is not None:
            try:
                length = int(raw_cl)
            except ValueError as exc:
                raise _InvalidHttpRequestError("invalid content length") from exc
            if length < 0:
                raise _InvalidHttpRequestError("invalid content length")
            if length > self.max_body_bytes:
                raise _BodyTooLargeError()
            if expect == "100-continue":
                writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                await writer.drain()
            body = await reader.readexactly(length) if length else b""
            return method, target, version, headers_list, body

        return method, target, version, headers_list, b""

    async def _read_chunked_body(self, reader: asyncio.StreamReader) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            line = await reader.readuntil(b"\r\n")
            size_hex = line[:-2].split(b";", 1)[0].strip()
            try:
                chunk_size = int(size_hex, 16)
            except ValueError as exc:
                raise _InvalidHttpRequestError("invalid chunk size") from exc
            if chunk_size < 0:
                raise _InvalidHttpRequestError("invalid chunk size")
            if total + chunk_size > self.max_body_bytes:
                raise _BodyTooLargeError()
            if chunk_size == 0:
                while True:
                    trailer = await reader.readuntil(b"\r\n")
                    if trailer == b"\r\n":
                        break
                break
            data = await reader.readexactly(chunk_size)
            crlf = await reader.readexactly(2)
            if crlf != b"\r\n":
                raise _InvalidHttpRequestError("malformed chunk terminator")
            chunks.append(data)
            total += chunk_size
        return b"".join(chunks)

    async def _run_agent_ws(
        self,
        realm_id: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        ws = WebSocketConnection(reader, writer, is_client=False)
        session = AgentSession(realm_id=realm_id, ws=ws)

        previous = self._agents.get(realm_id)
        self._agents[realm_id] = session
        if previous is not None and previous is not session:
            previous.fail_all(_AgentDisconnectedError("realm agent reconnected"))
            await previous.ws.close(4000, "superseded by new connection")

        LOGGER.info("Agent connected for realm '%s'", realm_id)

        async def _ping_loop() -> None:
            while not ws.closed:
                await asyncio.sleep(self.ping_interval)
                if ws.closed:
                    return
                if time.monotonic() - ws.last_pong_at > self.pong_timeout:
                    LOGGER.warning("Agent pong timeout for realm '%s'", realm_id)
                    await ws.close(1001, "pong timeout")
                    return
                try:
                    await ws.send_ping(b"paimon")
                except WebSocketError:
                    return

        ping_task = asyncio.create_task(_ping_loop())
        try:
            while True:
                raw_msg = await ws.recv_text()
                if raw_msg is None:
                    break
                ws.last_pong_at = time.monotonic()
                try:
                    msg = json.loads(raw_msg)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_type = msg.get("type")
                if msg_type == "http_response":
                    req_id = str(msg.get("id") or "")
                    fut = session.pending.pop(req_id, None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                elif msg_type == "ping":
                    try:
                        await ws.send_text(json.dumps({"type": "pong", "ts": msg.get("ts")}))
                    except WebSocketError:
                        break
        finally:
            ping_task.cancel()
            try:
                await ping_task
            except asyncio.CancelledError:
                pass
            if self._agents.get(realm_id) is session:
                del self._agents[realm_id]
            session.fail_all(_AgentDisconnectedError("realm agent disconnected"))
            await ws.close()
            LOGGER.info("Agent disconnected for realm '%s'", realm_id)

    async def _proxy_api_request(
        self,
        writer: asyncio.StreamWriter,
        *,
        realm_id: str,
        method: str,
        api_path: str,
        headers_list: list[tuple[str, str]],
        body: bytes,
        cors_origin: str | None,
        close: bool,
    ) -> None:
        session = self._agents.get(realm_id)
        if session is None or session.ws.closed:
            await self._send_json(
                writer,
                503,
                {"error": "realm agent is offline", "realm": realm_id},
                cors_origin=cors_origin,
                close=close,
            )
            return

        conn_header = ""
        for name, val in headers_list:
            if name.lower() == "connection":
                conn_header = val
                break
        extra_hop = {tok.strip().lower() for tok in conn_header.split(",") if tok.strip()}
        forward_headers: dict[str, str] = {}
        for name, val in headers_list:
            lname = name.lower()
            if lname in _HOP_BY_HOP_HEADERS or lname in extra_hop:
                continue
            forward_headers[name] = val

        req_id = uuid4().hex
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        session.pending[req_id] = fut

        frame: dict[str, object] = {
            "type": "http_request",
            "id": req_id,
            "method": method,
            "path": api_path,
            "headers": forward_headers,
        }
        if body:
            try:
                frame["body"] = body.decode("utf-8")
            except UnicodeDecodeError:
                frame["body"] = base64.b64encode(body).decode("ascii")
                frame["body_encoding"] = "base64"
        else:
            frame["body"] = ""

        try:
            await session.ws.send_text(json.dumps(frame, ensure_ascii=False))
        except (WebSocketClosed, WebSocketError, OSError):
            session.pending.pop(req_id, None)
            await self._send_json(
                writer,
                503,
                {"error": "realm agent is offline", "realm": realm_id},
                cors_origin=cors_origin,
                close=close,
            )
            return

        try:
            resp = await asyncio.wait_for(fut, timeout=self.request_timeout)
        except asyncio.TimeoutError:
            session.pending.pop(req_id, None)
            await self._send_json(
                writer,
                504,
                {"error": "realm agent request timed out"},
                cors_origin=cors_origin,
                close=close,
            )
            return
        except _AgentDisconnectedError:
            await self._send_json(
                writer,
                503,
                {"error": "realm agent disconnected", "realm": realm_id},
                cors_origin=cors_origin,
                close=close,
            )
            return

        try:
            status = int(resp.get("status", 502))
        except (TypeError, ValueError):
            status = 502
        if not 100 <= status <= 599:
            status = 502

        resp_headers = resp.get("headers") if isinstance(resp.get("headers"), dict) else {}
        content_type = "application/json; charset=utf-8"
        for k, v in resp_headers.items():
            if str(k).lower() == "content-type" and str(v).strip():
                content_type = str(v).strip()
                break

        raw_body = resp.get("body", "")
        if resp.get("body_encoding") == "base64" and isinstance(raw_body, str):
            payload = base64.b64decode(raw_body.encode("ascii"))
        elif isinstance(raw_body, (dict, list)):
            payload = json.dumps(raw_body, ensure_ascii=False).encode("utf-8")
        else:
            payload = str(raw_body).encode("utf-8")

        await self._send_raw(
            writer,
            status,
            payload,
            content_type=content_type,
            cache_control="no-store",
            cors_origin=cors_origin,
            close=close,
        )

    async def _serve_static_asset(
        self,
        writer: asyncio.StreamWriter,
        filename: str,
        *,
        head_only: bool = False,
        close: bool = False,
    ) -> None:
        if filename not in _STATIC_PWA_FILES:
            await self._send_json(writer, 404, {"error": "not found"}, close=close)
            return
        try:
            if filename in {"index.html", "assets/app.js", "assets/app.css"} and (self.pwa_dist_dir / filename).is_file():
                payload = (self.pwa_dist_dir / filename).read_bytes()
            else:
                payload = (self.pwa_dir / filename).read_bytes()
        except OSError:
            await self._send_json(writer, 404, {"error": "PWA asset not found"}, close=close)
            return

        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        if filename == "manifest.webmanifest":
            content_type = "application/manifest+json"
        elif filename.endswith(".js"):
            content_type = "application/javascript; charset=utf-8"
        elif filename.endswith(".css"):
            content_type = "text/css; charset=utf-8"
        elif filename.endswith(".html"):
            content_type = "text/html; charset=utf-8"

        await self._send_raw(
            writer,
            200,
            payload,
            content_type=content_type,
            cache_control="no-cache",
            head_only=head_only,
            close=close,
        )

    async def _send_json(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        body: dict,
        *,
        cors_origin: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
        head_only: bool = False,
        close: bool = False,
    ) -> None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        await self._send_raw(
            writer,
            status,
            payload,
            content_type="application/json; charset=utf-8",
            cache_control="no-store",
            cors_origin=cors_origin,
            extra_headers=extra_headers,
            head_only=head_only,
            close=close,
        )

    async def _send_raw(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        payload: bytes,
        *,
        content_type: str,
        cache_control: str,
        cors_origin: str | None = None,
        extra_headers: Mapping[str, str] | None = None,
        head_only: bool = False,
        close: bool = False,
    ) -> None:
        try:
            reason = HTTPStatus(status).phrase
        except ValueError:
            reason = "OK" if status < 400 else "Error"
        headers = [
            f"HTTP/1.1 {status} {reason}",
            f"Content-Type: {content_type}",
            f"Content-Length: {len(payload)}",
            f"Cache-Control: {cache_control}",
            "X-Content-Type-Options: nosniff",
            "Referrer-Policy: no-referrer",
            "X-Frame-Options: DENY",
            f"Content-Security-Policy: {RELAY_CSP}",
            f"Connection: {'close' if close else 'keep-alive'}",
        ]
        if cors_origin:
            headers.append(f"Access-Control-Allow-Origin: {cors_origin}")
            headers.append("Vary: Origin")
        if extra_headers:
            for k, v in extra_headers.items():
                headers.append(f"{k}: {v}")
        raw_head = ("\r\n".join(headers) + "\r\n\r\n").encode("latin-1")
        writer.write(raw_head if head_only else raw_head + payload)
        await writer.drain()


def build_relay_server_from_env(env: Mapping[str, str] | None = None) -> RelayServer:
    source = os.environ if env is None else env
    host = str(source.get("RELAY_HOST") or "0.0.0.0").strip()
    port = int(source.get("PORT") or source.get("RELAY_PORT") or 8080)
    pwa_dir = str(source.get("RELAY_PWA_DIR") or "").strip() or None
    request_timeout = float(source.get("RELAY_REQUEST_TIMEOUT") or 60.0)
    ping_interval = float(source.get("RELAY_PING_INTERVAL") or 25.0)
    pong_timeout = float(source.get("RELAY_PONG_TIMEOUT") or 60.0)
    secrets = load_realm_secrets(source)
    allowed_origins = parse_relay_allowed_origins(source.get("RELAY_ALLOWED_ORIGINS"))
    return RelayServer(
        host=host,
        port=port,
        pwa_dir=pwa_dir,
        realm_secrets=secrets,
        allowed_origins=allowed_origins,
        request_timeout=request_timeout,
        ping_interval=ping_interval,
        pong_timeout=pong_timeout,
    )


async def _run_main() -> None:
    logging.basicConfig(
        level=os.environ.get("RELAY_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    server = build_relay_server_from_env()
    if not server.realm_secrets:
        LOGGER.warning("No RELAY_SECRET_<REALM> or RELAY_REALM_SECRETS configured; all agent WebSockets will be rejected.")
    await server.start()
    LOGGER.info(
        "PAIMON relay listening on %s:%s (configured realms: %s)",
        server.host,
        server.bound_port,
        ", ".join(sorted(server.realm_secrets)) or "none",
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:
                pass

    try:
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await server.stop()


def main() -> int:
    try:
        asyncio.run(_run_main())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
