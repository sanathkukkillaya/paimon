"""Minimal stdlib-only RFC 6455 WebSocket helpers for the PAIMON relay."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import struct
import time
from typing import Mapping


WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class WebSocketError(Exception):
    """Base error for WebSocket framing or lifecycle failures."""


class WebSocketProtocolError(WebSocketError):
    """Raised when a peer violates RFC 6455."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class WebSocketClosed(WebSocketError):
    """Raised when attempting to use a closed WebSocket."""


def compute_accept_key(client_key: str) -> str:
    digest = hashlib.sha1((client_key.strip() + WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def is_websocket_upgrade(headers: Mapping[str, str]) -> bool:
    lower = {str(k).lower(): str(v) for k, v in headers.items()}
    upgrade = lower.get("upgrade", "").strip().lower()
    conn_tokens = {part.strip().lower() for part in lower.get("connection", "").split(",") if part.strip()}
    key = lower.get("sec-websocket-key", "").strip()
    return upgrade == "websocket" and "upgrade" in conn_tokens and bool(key)


def _xor_mask(data: bytes, mask: bytes) -> bytes:
    if not data:
        return b""
    n = len(data)
    repeated = (mask * ((n + 3) // 4))[:n]
    return (int.from_bytes(data, "little") ^ int.from_bytes(repeated, "little")).to_bytes(n, "little")


class WebSocketConnection:
    """Async RFC 6455 WebSocket connection over asyncio StreamReader/StreamWriter."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        is_client: bool,
        max_message_bytes: int = 2 * 1024 * 1024,
    ):
        self._reader = reader
        self._writer = writer
        self._is_client = bool(is_client)
        self._max_message_bytes = max(1024, int(max_message_bytes))
        self._write_lock = asyncio.Lock()
        self._closed = False
        self._close_sent = False
        self.last_pong_at = time.monotonic()

    @property
    def closed(self) -> bool:
        return self._closed or self._writer.is_closing()

    async def send_text(self, text: str) -> None:
        await self._send_frame(OP_TEXT, text.encode("utf-8"))

    async def send_bytes(self, data: bytes) -> None:
        await self._send_frame(OP_BINARY, bytes(data))

    async def send_ping(self, payload: bytes = b"") -> None:
        await self._send_frame(OP_PING, payload[:125])

    async def send_pong(self, payload: bytes = b"") -> None:
        await self._send_frame(OP_PONG, payload[:125])

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if self._closed:
            return
        self._closed = True
        payload = struct.pack("!H", code) + reason.encode("utf-8")[:123]
        try:
            if not self._close_sent and not self._writer.is_closing():
                await self._send_frame(OP_CLOSE, payload, allow_while_closing=True)
                self._close_sent = True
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
                raise WebSocketClosed("websocket is closed")
            first_byte = 0x80 | (opcode & 0x0F)
            length = len(payload)
            mask_bit = 0x80 if self._is_client else 0x00

            if length < 126:
                header = bytes([first_byte, mask_bit | length])
            elif length <= 0xFFFF:
                header = bytes([first_byte, mask_bit | 126]) + struct.pack("!H", length)
            else:
                header = bytes([first_byte, mask_bit | 127]) + struct.pack("!Q", length)

            if self._is_client:
                mask = os.urandom(4)
                frame = header + mask + _xor_mask(payload, mask)
            else:
                frame = header + payload

            self._writer.write(frame)
            await self._writer.drain()

    async def _read_frame(self) -> tuple[bool, int, bytes]:
        head = await self._reader.readexactly(2)
        b0, b1 = head[0], head[1]
        fin = bool(b0 & 0x80)
        if b0 & 0x70:
            raise WebSocketProtocolError(1002, "reserved bits set")
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        if length == 126:
            length = struct.unpack("!H", await self._reader.readexactly(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", await self._reader.readexactly(8))[0]

        if length > self._max_message_bytes:
            raise WebSocketProtocolError(1009, "frame exceeds maximum size")

        require_masked = not self._is_client
        if require_masked and not masked:
            raise WebSocketProtocolError(1002, "client frame must be masked")
        if not require_masked and masked:
            raise WebSocketProtocolError(1002, "server frame must not be masked")

        mask = await self._reader.readexactly(4) if masked else b""
        payload = await self._reader.readexactly(length) if length else b""
        if masked and payload:
            payload = _xor_mask(payload, mask)
        return fin, opcode, payload

    async def recv_text(self) -> str | None:
        """Read next complete text message, returning None on clean close."""
        fragments: list[bytes] = []
        total_len = 0
        msg_opcode: int | None = None

        while True:
            try:
                fin, opcode, payload = await self._read_frame()
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self._closed = True
                return None
            except WebSocketProtocolError as exc:
                await self.close(exc.code, str(exc))
                return None

            if opcode >= 0x8:
                if not fin or len(payload) > 125:
                    await self.close(1002, "invalid control frame")
                    return None
                if opcode == OP_CLOSE:
                    code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1000
                    await self.close(code)
                    return None
                if opcode == OP_PING:
                    try:
                        await self.send_pong(payload)
                    except WebSocketError:
                        return None
                    continue
                if opcode == OP_PONG:
                    self.last_pong_at = time.monotonic()
                    continue
                await self.close(1002, "unknown control opcode")
                return None

            if opcode in (OP_TEXT, OP_BINARY):
                if msg_opcode is not None:
                    await self.close(1002, "unexpected data frame during fragmented message")
                    return None
                msg_opcode = opcode
                total_len += len(payload)
                if total_len > self._max_message_bytes:
                    await self.close(1009, "message exceeds maximum size")
                    return None
                if fin:
                    if msg_opcode != OP_TEXT:
                        await self.close(1003, "expected text message")
                        return None
                    try:
                        return payload.decode("utf-8")
                    except UnicodeDecodeError:
                        await self.close(1007, "invalid UTF-8")
                        return None
                fragments.append(payload)
            elif opcode == OP_CONT:
                if msg_opcode is None:
                    await self.close(1002, "unexpected continuation frame")
                    return None
                total_len += len(payload)
                if total_len > self._max_message_bytes:
                    await self.close(1009, "message exceeds maximum size")
                    return None
                fragments.append(payload)
                if fin:
                    raw = b"".join(fragments)
                    if msg_opcode != OP_TEXT:
                        await self.close(1003, "expected text message")
                        return None
                    try:
                        return raw.decode("utf-8")
                    except UnicodeDecodeError:
                        await self.close(1007, "invalid UTF-8")
                        return None
            else:
                await self.close(1002, "unknown data opcode")
                return None
