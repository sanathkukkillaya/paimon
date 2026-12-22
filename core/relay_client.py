"""Outbound Cloud Relay WebSocket client for PAIMON PC realms.

Opens a persistent outbound `wss://` (or loopback `ws://`) connection from the
local PC's `pwa_server.py` to the stateless Northflank relay service at
`/ws/agent/<realmId>`, dispatching incoming `/r/<realmId>/api/...` requests to
`LocalPaimonApi.handle(...)` on worker threads without blocking the WebSocket loop.
"""
from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import hashlib
import hmac
import json
import logging
import os
import re
import ssl
import struct
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit

LOGGER = logging.getLogger("paimon.relay_client")

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_REALM_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

_OP_CONT = 0x0
_OP_TEXT = 0x1
_OP_BINARY = 0x2
_OP_CLOSE = 0x8
_OP_PING = 0x9
_OP_PONG = 0xA

_MAX_BODY_BYTES = 1024 * 1024
_MAX_WS_MESSAGE_BYTES = 2 * 1024 * 1024


class RelayConfigError(ValueError):
    """Raised when PAIMON_RELAY_URL or PAIMON_RELAY_SECRET is invalid."""


def normalize_relay_ws_url(raw_url: str, realm: str) -> str:
    """Validate PAIMON_RELAY_URL and build the outbound `/ws/agent/<realm>` URL."""
    clean_realm = str(realm or "").strip().lower()
    if not _REALM_RE.fullmatch(clean_realm):
        raise RelayConfigError("realm name must match ^[a-z0-9][a-z0-9_-]*$")

    text = str(raw_url or "").strip()
    if not text:
        raise RelayConfigError("PAIMON_RELAY_URL cannot be empty")

    parsed = urlsplit(text)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if parsed.username is not None or parsed.password is not None:
        raise RelayConfigError("PAIMON_RELAY_URL cannot contain userinfo")
    if parsed.query or parsed.fragment or not host:
        raise RelayConfigError("PAIMON_RELAY_URL must be a clean base URL without query or fragment")

    if scheme in {"https", "wss"}:
        ws_scheme = "wss"
    elif scheme in {"http", "ws"}:
        if host not in _LOOPBACK_HOSTS:
            raise RelayConfigError("PAIMON_RELAY_URL must use https:// or wss:// for non-loopback hosts")
        ws_scheme = "ws"
    else:
        raise RelayConfigError("PAIMON_RELAY_URL must use https://, wss://, or loopback http:// / ws://")

    # Validate port bounds if specified.
    _ = parsed.port
    base_path = parsed.path.rstrip("/")
    if re.fullmatch(r"/r/[a-z0-9][a-z0-9_-]*", base_path, re.IGNORECASE):
        base_path = ""
    if base_path.endswith(f"/ws/agent/{clean_realm}"):
        ws_path = base_path
    else:
        ws_path = f"{base_path}/ws/agent/{clean_realm}"
    return f"{ws_scheme}://{parsed.netloc}{ws_path}"


def _xor_mask(data: bytes, mask: bytes) -> bytes:
    if not data:
        return b""
    n = len(data)
    repeated = (mask * ((n + 3) // 4))[:n]
    return (int.from_bytes(data, "little") ^ int.from_bytes(repeated, "little")).to_bytes(n, "little")


def _compute_accept_key(client_key: str) -> str:
    digest = hashlib.sha1((client_key + _WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


class _ClientWebSocket:
    """Minimal asyncio RFC 6455 client WebSocket."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        max_message_bytes: int = _MAX_WS_MESSAGE_BYTES,
    ):
        self._reader = reader
        self._writer = writer
        self._max_message_bytes = max_message_bytes
        self._write_lock = asyncio.Lock()
        self._closed = False
        self.last_pong_at = time.monotonic()

    @property
    def closed(self) -> bool:
        return self._closed or self._writer.is_closing()

    async def send_text(self, text: str) -> None:
        await self._send_frame(_OP_TEXT, text.encode("utf-8"))

    async def send_ping(self, payload: bytes = b"") -> None:
        await self._send_frame(_OP_PING, payload[:125])

    async def send_pong(self, payload: bytes = b"") -> None:
        await self._send_frame(_OP_PONG, payload[:125])

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if self._closed:
            return
        self._closed = True
        payload = struct.pack("!H", code) + reason.encode("utf-8")[:123]
        try:
            if not self._writer.is_closing():
                await self._send_frame(_OP_CLOSE, payload, allow_while_closing=True)
        except OSError:
            pass
        try:
            self._writer.close()
            await self._writer.wait_closed()
        except OSError:
            pass

    async def _send_frame(self, opcode: int, payload: bytes, *, allow_while_closing: bool = False) -> None:
        async with self._write_lock:
            if (self._closed and not allow_while_closing) or self._writer.is_closing():
                raise ConnectionError("websocket is closed")
            first_byte = 0x80 | (opcode & 0x0F)
            length = len(payload)
            if length < 126:
                header = bytes([first_byte, 0x80 | length])
            elif length <= 0xFFFF:
                header = bytes([first_byte, 0x80 | 126]) + struct.pack("!H", length)
            else:
                header = bytes([first_byte, 0x80 | 127]) + struct.pack("!Q", length)
            mask = os.urandom(4)
            frame = header + mask + _xor_mask(payload, mask)
            self._writer.write(frame)
            await self._writer.drain()

    async def _read_frame(self) -> tuple[bool, int, bytes]:
        head = await self._reader.readexactly(2)
        b0, b1 = head[0], head[1]
        fin = bool(b0 & 0x80)
        if b0 & 0x70:
            raise ValueError("reserved bits set")
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        if masked:
            raise ValueError("server frame must not be masked")
        length = b1 & 0x7F
        if length == 126:
            length = struct.unpack("!H", await self._reader.readexactly(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", await self._reader.readexactly(8))[0]
        if length > self._max_message_bytes:
            raise ValueError("frame exceeds maximum size")
        payload = await self._reader.readexactly(length) if length else b""
        return fin, opcode, payload

    async def recv_text(self) -> str | None:
        fragments: list[bytes] = []
        total_len = 0
        msg_opcode: int | None = None

        while True:
            try:
                fin, opcode, payload = await self._read_frame()
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self._closed = True
                return None
            except ValueError as exc:
                await self.close(1002, str(exc))
                return None

            if opcode >= 0x8:
                if not fin or len(payload) > 125:
                    await self.close(1002, "invalid control frame")
                    return None
                if opcode == _OP_CLOSE:
                    code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1000
                    await self.close(code)
                    return None
                if opcode == _OP_PING:
                    try:
                        await self.send_pong(payload)
                    except (ConnectionError, OSError):
                        return None
                    continue
                if opcode == _OP_PONG:
                    self.last_pong_at = time.monotonic()
                    continue
                await self.close(1002, "unknown control opcode")
                return None

            if opcode in (_OP_TEXT, _OP_BINARY):
                if msg_opcode is not None:
                    await self.close(1002, "unexpected data frame")
                    return None
                msg_opcode = opcode
                total_len += len(payload)
                if total_len > self._max_message_bytes:
                    await self.close(1009, "message too large")
                    return None
                if fin:
                    if msg_opcode != _OP_TEXT:
                        await self.close(1003, "expected text message")
                        return None
                    return payload.decode("utf-8", errors="replace")
                fragments.append(payload)
            elif opcode == _OP_CONT:
                if msg_opcode is None:
                    await self.close(1002, "unexpected continuation")
                    return None
                total_len += len(payload)
                if total_len > self._max_message_bytes:
                    await self.close(1009, "message too large")
                    return None
                fragments.append(payload)
                if fin:
                    if msg_opcode != _OP_TEXT:
                        await self.close(1003, "expected text message")
                        return None
                    return b"".join(fragments).decode("utf-8", errors="replace")
            else:
                await self.close(1002, "unknown data opcode")
                return None


class RelayClient:
    """Background outbound WebSocket client bridging relay requests to `LocalPaimonApi`."""

    def __init__(
        self,
        *,
        relay_url: str,
        realm: str,
        secret: str,
        api: Any,
        max_workers: int = 8,
        connect_timeout: float = 15.0,
        ping_interval: float = 25.0,
        pong_timeout: float = 60.0,
        initial_backoff: float = 1.0,
        max_backoff: float = 30.0,
        ssl_context: ssl.SSLContext | None = None,
        on_status: Callable[[str], None] | None = None,
    ):
        self.realm = str(realm or "").strip().lower()
        self.ws_url = normalize_relay_ws_url(relay_url, self.realm)
        self.secret = str(secret or "").strip()
        if not self.secret:
            raise RelayConfigError("PAIMON_RELAY_SECRET cannot be empty")
        self.api = api
        self.max_workers = max(1, int(max_workers))
        self.connect_timeout = max(1.0, float(connect_timeout))
        self.ping_interval = max(1.0, float(ping_interval))
        self.pong_timeout = max(2.0, float(pong_timeout))
        self.initial_backoff = max(0.05, float(initial_backoff))
        self.max_backoff = max(self.initial_backoff, float(max_backoff))
        self.ssl_context = ssl_context
        self.on_status = on_status

        self._stop_event = threading.Event()
        self._connected_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._async_stop: asyncio.Event | None = None
        self._executor: concurrent.futures.ThreadPoolExecutor | None = None

    @property
    def connected(self) -> bool:
        return self._connected_event.is_set()

    def wait_connected(self, timeout: float = 5.0) -> bool:
        return self._connected_event.wait(timeout=timeout)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix=f"paimon-relay-{self.realm}",
        )
        self._thread = threading.Thread(
            target=self._run_thread,
            name=f"paimon-relay-loop-{self.realm}",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        self._connected_event.clear()
        loop = self._loop
        async_stop = self._async_stop
        if loop is not None and async_stop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(async_stop.set)
            except RuntimeError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    def _emit_status(self, status: str) -> None:
        if self.on_status is not None:
            try:
                self.on_status(status)
            except Exception:  # noqa: BLE001
                pass

    def _run_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._async_stop = asyncio.Event()
        if self._stop_event.is_set():
            self._async_stop.set()
        try:
            loop.run_until_complete(self._connect_loop())
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()
            self._loop = None
            self._async_stop = None

    async def _connect_loop(self) -> None:
        assert self._async_stop is not None
        backoff = self.initial_backoff
        while not self._stop_event.is_set() and not self._async_stop.is_set():
            connected_at = time.monotonic()
            try:
                await self._run_single_connection()
                if time.monotonic() - connected_at >= 5.0:
                    backoff = self.initial_backoff
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001
                if not self._stop_event.is_set():
                    LOGGER.warning("Relay connection error (%s): %s", self.realm, exc)
                    self._emit_status(f"error: {exc}")
            finally:
                self._connected_event.clear()

            if self._stop_event.is_set() or self._async_stop.is_set():
                break

            try:
                await asyncio.wait_for(self._async_stop.wait(), timeout=backoff)
                break
            except asyncio.TimeoutError:
                pass
            backoff = min(self.max_backoff, backoff * 2.0)

    async def _open_websocket(self) -> _ClientWebSocket:
        parsed = urlsplit(self.ws_url)
        is_tls = parsed.scheme == "wss"
        host = parsed.hostname or ""
        port = parsed.port or (443 if is_tls else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        ssl_ctx = None
        if is_tls:
            ssl_ctx = self.ssl_context or ssl.create_default_context()

        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(
                host,
                port,
                ssl=ssl_ctx,
                server_hostname=host if is_tls else None,
            ),
            timeout=self.connect_timeout,
        )
        try:
            ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
            host_header = parsed.netloc
            req = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {host_header}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {ws_key}\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                f"Authorization: Bearer {self.secret}\r\n"
                "User-Agent: PaimonRelayClient/1\r\n"
                "\r\n"
            ).encode("ascii")
            writer.write(req)
            await asyncio.wait_for(writer.drain(), timeout=self.connect_timeout)

            try:
                resp = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=self.connect_timeout)
                raw_head = resp
            except asyncio.IncompleteReadError as exc:
                raise ConnectionError("relay closed connection during handshake") from exc
            head_lines = raw_head[:-4].decode("latin-1").split("\r\n")
            status_line = head_lines[0] if head_lines else ""
            parts = status_line.split(" ", 2)
            status_code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
            if status_code != 101:
                raise ConnectionError(f"relay handshake rejected with HTTP {status_code or 'invalid'}")

            headers_lower: dict[str, str] = {}
            for line in head_lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers_lower[k.strip().lower()] = v.strip()

            expected_accept = _compute_accept_key(ws_key)
            presented_accept = headers_lower.get("sec-websocket-accept", "")
            if not hmac.compare_digest(presented_accept.encode("ascii"), expected_accept.encode("ascii")):
                raise ConnectionError("relay handshake returned invalid Sec-WebSocket-Accept")

            return _ClientWebSocket(reader, writer)
        except Exception:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            raise

    async def _run_single_connection(self) -> None:
        assert self._async_stop is not None
        ws = await self._open_websocket()
        self._connected_event.set()
        self._emit_status("connected")
        LOGGER.info("Connected to PAIMON relay for realm '%s'", self.realm)

        in_flight: set[asyncio.Task] = set()

        async def _ping_loop() -> None:
            while not ws.closed and not self._async_stop.is_set():
                await asyncio.sleep(self.ping_interval)
                if ws.closed or self._async_stop.is_set():
                    return
                if time.monotonic() - ws.last_pong_at > self.pong_timeout:
                    LOGGER.warning("Relay heartbeat timeout for realm '%s'", self.realm)
                    await ws.close(1001, "pong timeout")
                    return
                try:
                    await ws.send_ping(b"paimon")
                except (ConnectionError, OSError):
                    return

        async def _stop_watcher() -> None:
            await self._async_stop.wait()
            await ws.close(1000, "client stopping")

        ping_task = asyncio.create_task(_ping_loop())
        stop_task = asyncio.create_task(_stop_watcher())
        try:
            while not self._async_stop.is_set():
                raw = await ws.recv_text()
                if raw is None:
                    break
                ws.last_pong_at = time.monotonic()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_type = msg.get("type")
                if msg_type == "http_request":
                    task = asyncio.create_task(self._dispatch_request(ws, msg))
                    in_flight.add(task)
                    task.add_done_callback(in_flight.discard)
                elif msg_type == "ping":
                    try:
                        await ws.send_text(json.dumps({"type": "pong", "ts": msg.get("ts")}))
                    except (ConnectionError, OSError):
                        break
        finally:
            self._connected_event.clear()
            ping_task.cancel()
            stop_task.cancel()
            for task in list(in_flight):
                task.cancel()
            await asyncio.gather(ping_task, stop_task, *in_flight, return_exceptions=True)
            await ws.close()
            self._emit_status("disconnected")

    async def _dispatch_request(self, ws: _ClientWebSocket, msg: dict) -> None:
        req_id = str(msg.get("id") or "")
        loop = asyncio.get_running_loop()
        try:
            resp_frame = await loop.run_in_executor(self._executor, self._execute_sync_request, msg)
        except Exception:  # noqa: BLE001
            LOGGER.exception("Unhandled error dispatching relayed request %s", req_id)
            resp_frame = {
                "type": "http_response",
                "id": req_id,
                "status": 500,
                "headers": {"Content-Type": "application/json; charset=utf-8"},
                "body": json.dumps({"error": "internal relay client error"}),
            }
        if not ws.closed:
            try:
                await ws.send_text(json.dumps(resp_frame, ensure_ascii=False))
            except (ConnectionError, OSError):
                pass

    def _execute_sync_request(self, msg: dict) -> dict:
        req_id = str(msg.get("id") or "")
        method = str(msg.get("method") or "GET").upper()
        path = str(msg.get("path") or "/")
        headers = msg.get("headers") if isinstance(msg.get("headers"), dict) else {}

        raw_body = msg.get("body", "")
        if msg.get("body_encoding") == "base64" and isinstance(raw_body, str):
            try:
                body: str | bytes = base64.b64decode(raw_body.encode("ascii"))
            except Exception:  # noqa: BLE001
                return {
                    "type": "http_response",
                    "id": req_id,
                    "status": 400,
                    "headers": {"Content-Type": "application/json; charset=utf-8"},
                    "body": json.dumps({"error": "invalid base64 body"}),
                }
        elif isinstance(raw_body, (dict, list)):
            body = json.dumps(raw_body, ensure_ascii=False)
        else:
            body = str(raw_body or "")

        body_bytes_len = len(body) if isinstance(body, bytes) else len(body.encode("utf-8"))
        if body_bytes_len > _MAX_BODY_BYTES:
            return {
                "type": "http_response",
                "id": req_id,
                "status": 413,
                "headers": {"Content-Type": "application/json; charset=utf-8"},
                "body": json.dumps({"error": "request body too large"}),
            }

        try:
            response = self.api.handle(method, path, headers, body)
            status = int(response.status)
            payload_json = response.to_json()
        except Exception:  # noqa: BLE001
            LOGGER.exception("LocalPaimonApi failed for relayed %s %s", method, path)
            status = 500
            payload_json = json.dumps({"error": "internal server error"})

        return {
            "type": "http_response",
            "id": req_id,
            "status": status,
            "headers": {"Content-Type": "application/json; charset=utf-8"},
            "body": payload_json,
        }
