"""Offline unit & end-to-end integration tests for the PAIMON Cloud Relay."""
from __future__ import annotations

import asyncio
import base64
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.realm import RealmConfig  # noqa: E402
from celestia.tokens import FilePairingCodeStore, FileTokenStore  # noqa: E402
from core.local_api import LocalPaimonApi  # noqa: E402
from core.managed_worker import build_managed_worker  # noqa: E402
from core.realm_environment import REALM_CONFIG_KEYS, clear_realm_settings  # noqa: E402
from core.relay_client import (  # noqa: E402
    RelayClient,
    RelayConfigError,
    _xor_mask,
    normalize_relay_ws_url,
)
from relay.server import (  # noqa: E402
    RELAY_CSP,
    RelayServer,
    load_realm_secrets,
)
from relay.ws import WebSocketConnection, compute_accept_key  # noqa: E402


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)

    def get_response(self, _messages):
        return self.replies.pop(0)

    def stream_response(self, messages):
        yield self.get_response(messages)


def final(text):
    return json.dumps({"action": "final", "answer": text})


class _RelayServerThread:
    """Run RelayServer on an ephemeral loopback port in a background thread."""

    def __init__(self, **server_kwargs):
        self.server = RelayServer(host="127.0.0.1", port=0, **server_kwargs)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._exc: BaseException | None = None

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self.server.start())
            self._ready.set()
            loop.run_until_complete(self.server.serve_forever())
        except asyncio.CancelledError:
            pass
        except BaseException as exc:  # noqa: BLE001
            self._exc = exc
            self._ready.set()
        finally:
            pending = asyncio.all_tasks(loop)
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

    def __enter__(self) -> "_RelayServerThread":
        self._thread.start()
        if not self._ready.wait(timeout=5.0):
            raise RuntimeError("RelayServerThread failed to start")
        if self._exc is not None:
            raise self._exc
        return self

    def __exit__(self, *_args) -> None:
        if self._loop is not None and not self._loop.is_closed():
            fut = asyncio.run_coroutine_threadsafe(self.server.stop(), self._loop)
            try:
                fut.result(timeout=5.0)
            except Exception:  # noqa: BLE001
                pass
        self._thread.join(timeout=5.0)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.bound_port}"


def _http_request(
    base_url: str,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(
        base_url + path,
        data=body,
        headers=headers or {},
        method=method.upper(),
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        try:
            data = exc.read()
            resp_headers = {k.lower(): v for k, v in exc.headers.items()}
            return int(exc.code), resp_headers, data
        finally:
            exc.close()


class RelayConfigAndEnvTests(unittest.TestCase):
    def test_realm_config_keys_include_and_scrub_relay_vars(self):
        for key in ("PAIMON_RELAY_URL", "PAIMON_RELAY_SECRET", "PAIMON_RELAY_ENABLED"):
            self.assertIn(key, REALM_CONFIG_KEYS)

        cleaned = clear_realm_settings({
            "PAIMON_RELAY_URL": "https://relay.example.com",
            "PAIMON_RELAY_SECRET": "rel_secret_1",
            "PAIMON_RELAY_ENABLED": "true",
            "PATH": "keep-me",
        })
        self.assertEqual(cleaned, {"PATH": "keep-me"})

    def test_load_realm_secrets_supports_per_realm_and_multi_realm_formats(self):
        self.assertEqual(
            load_realm_secrets({
                "RELAY_SECRET_PERSONAL": "sec-p",
                "RELAY_SECRET_OFFICE_LAB": "sec-ol",
            }),
            {"personal": "sec-p", "office_lab": "sec-ol", "office-lab": "sec-ol"},
        )
        self.assertEqual(
            load_realm_secrets({"RELAY_REALM_SECRETS": "personal=s1;office=s2"}),
            {"personal": "s1", "office": "s2"},
        )
        self.assertEqual(
            load_realm_secrets({"RELAY_REALM_SECRETS": '{"personal": "j1", "office": "j2"}'}),
            {"personal": "j1", "office": "j2"},
        )
        with self.assertRaises(ValueError):
            load_realm_secrets({"RELAY_REALM_SECRETS": "bad/realm=s1"})

    def test_normalize_relay_ws_url_enforces_tls_for_remote_and_builds_agent_path(self):
        self.assertEqual(
            normalize_relay_ws_url("https://relay.northflank.app/", "personal"),
            "wss://relay.northflank.app/ws/agent/personal",
        )
        self.assertEqual(
            normalize_relay_ws_url("https://relay.northflank.app/r/personal", "personal"),
            "wss://relay.northflank.app/ws/agent/personal",
        )
        self.assertEqual(
            normalize_relay_ws_url("http://127.0.0.1:8080", "office"),
            "ws://127.0.0.1:8080/ws/agent/office",
        )
        for bad in (
            "",
            "http://relay.northflank.app",
            "ws://relay.northflank.app",
            "https://user:pass@relay.northflank.app",
            "https://relay.northflank.app?foo=bar",
        ):
            with self.subTest(bad=bad), self.assertRaises(RelayConfigError):
                normalize_relay_ws_url(bad, "personal")


class WebSocketFramingTests(unittest.TestCase):
    def test_accept_key_and_xor_mask_roundtrip(self):
        # RFC 6455 section 4.2.2 test vector ("the sample nonce")
        rfc_nonce = base64.b64encode(b"the sample nonce").decode("ascii")
        self.assertEqual(
            compute_accept_key(rfc_nonce),
            "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=",
        )
        sample = b"hello paimon relay payload " * 50
        mask = b"\x37\xfa\x21\x3d"
        masked = _xor_mask(sample, mask)
        self.assertNotEqual(masked, sample)
        self.assertEqual(_xor_mask(masked, mask), sample)

    def test_fragmented_ws_message_and_interleaved_ping_pong(self):
        async def scenario():
            received_server: list[str] = []

            async def handle(reader, writer):
                ws = WebSocketConnection(reader, writer, is_client=False)
                msg = await ws.recv_text()
                if msg is not None:
                    received_server.append(msg)
                await ws.send_text("ack:" + (msg or ""))
                await ws.close()

            srv = await asyncio.start_server(handle, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                client_ws = WebSocketConnection(reader, writer, is_client=True)
                # Send a fragmented text message with an interleaved ping frame.
                # Frame 1: FIN=0, opcode=TEXT
                await client_ws._send_frame_raw_for_test if hasattr(client_ws, "_send_frame_raw_for_test") else None
                # Construct manual fragmented masked frames to test RFC 6455 reassembly.
                import os as _os
                import struct as _struct

                def pack_masked(fin_bit: int, opcode: int, data: bytes) -> bytes:
                    mask = _os.urandom(4)
                    hdr = bytes([fin_bit | opcode, 0x80 | len(data)])
                    return hdr + mask + _xor_mask(data, mask)

                writer.write(pack_masked(0x00, 0x1, b"part1-"))
                writer.write(pack_masked(0x80, 0x9, b"hb"))  # interleaved ping
                writer.write(pack_masked(0x80, 0x0, b"part2"))
                await writer.drain()

                reply = await client_ws.recv_text()
                self.assertEqual(reply, "ack:part1-part2")
                self.assertEqual(received_server, ["part1-part2"])
                await client_ws.close()
            finally:
                srv.close()
                await srv.wait_closed()

        asyncio.run(scenario())


class RelayEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _build_api(self, realm_name="personal", replies=None, bootstrap_token="boot-secret"):
        realm_dir = self.root / realm_name
        managed = build_managed_worker(
            memory_dir=realm_dir / "memory",
            ledger_path=realm_dir / "ledger.db",
            approvals_path=realm_dir / "approvals.db",
            realm=realm_name,
            llm=FakeLLM(replies or [final("relayed-answer")]),
        )
        cfg = RealmConfig(
            name=realm_name,
            env_file=self.root / f".env.{realm_name}",
            data_dir=realm_dir,
            skills_dir=realm_dir / "skills",
            pwa_enabled=True,
            token_auth_enabled=True,
            label=realm_name.capitalize(),
        )
        return LocalPaimonApi(
            managed.worker,
            token=bootstrap_token,
            realm_config=cfg,
            token_store=FileTokenStore(realm_dir / "tokens.json"),
            pairing_store=FilePairingCodeStore(realm_dir / "pairing_codes.json"),
        )

    def test_relay_serves_pwa_shell_healthz_and_strict_csp(self):
        with _RelayServerThread(realm_secrets={"personal": "rel-secret-1"}) as srv:
            status, headers, body = _http_request(srv.base_url, "GET", "/healthz")
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(body)["ok"])
            self.assertEqual(headers["content-security-policy"], RELAY_CSP)
            self.assertEqual(headers["x-content-type-options"], "nosniff")
            self.assertEqual(headers["x-frame-options"], "DENY")

            for route in ("/", "/r/personal", "/assets/app.js", "/assets/app.css", "/manifest.webmanifest", "/sw.js", "/icon.svg"):
                st, hdrs, data = _http_request(srv.base_url, "GET", route)
                self.assertEqual(st, 200, f"failed on {route}")
                self.assertEqual(hdrs["content-security-policy"], RELAY_CSP)
                self.assertGreater(len(data), 10)
                if route == "/sw.js":
                    sw_text = data.decode("utf-8")
                    self.assertIn("RELAY_API_RE", sw_text)
                    self.assertIn(r"\/r\/", sw_text)

    def test_offline_realm_returns_503_and_invalid_agent_secret_is_rejected(self):
        with _RelayServerThread(realm_secrets={"personal": "correct-secret"}) as srv:
            status, _hdrs, body = _http_request(srv.base_url, "GET", "/r/personal/api/info")
            self.assertEqual(status, 503)
            self.assertIn("offline", json.loads(body)["error"].lower())

            # Wrong secret fails WebSocket handshake with 401
            ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
            conn = http.client.HTTPConnection("127.0.0.1", srv.server.bound_port, timeout=3)
            try:
                conn.request(
                    "GET",
                    "/ws/agent/personal",
                    headers={
                        "Upgrade": "websocket",
                        "Connection": "Upgrade",
                        "Sec-WebSocket-Key": ws_key,
                        "Sec-WebSocket-Version": "13",
                        "Authorization": "Bearer wrong-secret",
                    },
                )
                resp = conn.getresponse()
                self.assertEqual(resp.status, 401)
            finally:
                conn.close()

            # Unconfigured realm also fails closed with 401
            conn2 = http.client.HTTPConnection("127.0.0.1", srv.server.bound_port, timeout=3)
            try:
                conn2.request(
                    "GET",
                    "/ws/agent/unknown",
                    headers={
                        "Upgrade": "websocket",
                        "Connection": "Upgrade",
                        "Sec-WebSocket-Key": ws_key,
                        "Sec-WebSocket-Version": "13",
                        "Authorization": "Bearer correct-secret",
                    },
                )
                resp2 = conn2.getresponse()
                self.assertEqual(resp2.status, 401)
            finally:
                conn2.close()

    def test_end_to_end_pairing_device_token_task_and_delete_over_relay(self):
        api = self._build_api("personal", replies=[final("hello from local pc")], bootstrap_token="boot-secret")
        with _RelayServerThread(realm_secrets={"personal": "relay-secret-p"}) as srv:
            client = RelayClient(
                relay_url=srv.base_url,
                realm="personal",
                secret="relay-secret-p",
                api=api,
                ping_interval=1.5,
                pong_timeout=5.0,
            )
            client.start()
            try:
                self.assertTrue(client.wait_connected(timeout=5.0))

                # 1) Public /info works through /r/personal/api/info
                st, _h, body = _http_request(srv.base_url, "GET", "/r/personal/api/info")
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(body)["realm"], "personal")

                # 2) Protected route without Authorization still gets 401 from LocalPaimonApi
                st, _h, _b = _http_request(srv.base_url, "GET", "/r/personal/api/realm")
                self.assertEqual(st, 401)

                # 3) Pair using bootstrap_token to obtain a per-device pmn_... token
                st, _h, pair_body = _http_request(
                    srv.base_url,
                    "POST",
                    "/r/personal/api/pair",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"bootstrap_token": "boot-secret", "label": "Pixel 9"}).encode("utf-8"),
                )
                self.assertEqual(st, 200)
                paired = json.loads(pair_body)
                device_token = paired["token"]
                device_id = paired["device"]["id"]
                self.assertTrue(device_token.startswith("pmn_"))

                # 4) Authorization header is forwarded end-to-end; submit task via pmn_... token
                st, _h, task_body = _http_request(
                    srv.base_url,
                    "POST",
                    "/r/personal/api/tasks",
                    headers={
                        "Authorization": f"Bearer {device_token}",
                        "Content-Type": "application/json",
                    },
                    body=json.dumps({"task_id": "t-rel-1", "prompt": "hi via relay"}).encode("utf-8"),
                )
                self.assertEqual(st, 200)
                task_json = json.loads(task_body)
                self.assertEqual(task_json["task"]["state"], "complete")
                self.assertEqual(task_json["task"]["message"], "hello from local pc")

                # 5) DELETE method works end-to-end (revoke device token)
                st, _h, del_body = _http_request(
                    srv.base_url,
                    "DELETE",
                    f"/r/personal/api/devices/{device_id}",
                    headers={"Authorization": f"Bearer {device_token}"},
                )
                self.assertEqual(st, 200)
                self.assertTrue(json.loads(del_body)["device"]["revoked"])

                # 6) Revoked device token is now rejected with 401
                st, _h, _b = _http_request(
                    srv.base_url,
                    "GET",
                    "/r/personal/api/realm",
                    headers={"Authorization": f"Bearer {device_token}"},
                )
                self.assertEqual(st, 401)
            finally:
                client.stop()

            # After client stops, relay immediately reports 503 offline
            deadline = time.monotonic() + 3.0
            st = 0
            while time.monotonic() < deadline:
                st, _h, _b = _http_request(srv.base_url, "GET", "/r/personal/api/info")
                if st == 503:
                    break
                time.sleep(0.05)
            self.assertEqual(st, 503)

    def test_body_size_limit_and_request_timeout_and_disconnect_mid_request(self):
        # 1) Body size limit (413)
        with _RelayServerThread(realm_secrets={"personal": "s"}, max_body_bytes=2048) as srv:
            oversized = b"x" * 4096
            st, _h, body = _http_request(
                srv.base_url,
                "POST",
                "/r/personal/api/tasks",
                headers={"Content-Type": "application/json"},
                body=oversized,
            )
            self.assertEqual(st, 413)
            self.assertIn("too large", json.loads(body)["error"].lower())

        # 2) Timeout (504) when worker blocks longer than relay request_timeout
        release_slow = threading.Event()

        class SlowApi:
            def handle(self, _method, _path, _headers, _body):
                release_slow.wait(timeout=3.0)
                from core.local_api import ApiResponse
                return ApiResponse(200, {"late": True})

        with _RelayServerThread(realm_secrets={"personal": "s"}, request_timeout=0.5) as srv:
            client = RelayClient(relay_url=srv.base_url, realm="personal", secret="s", api=SlowApi())
            client.start()
            try:
                self.assertTrue(client.wait_connected(timeout=5.0))
                st, _h, body = _http_request(srv.base_url, "GET", "/r/personal/api/state", timeout=5.0)
                self.assertEqual(st, 504)
                self.assertIn("timed out", json.loads(body)["error"].lower())
            finally:
                release_slow.set()
                client.stop()

        # 3) Disconnect mid-request returns 503 promptly
        entered = threading.Event()
        release = threading.Event()

        class BlockingApi:
            def handle(self, _method, _path, _headers, _body):
                entered.set()
                release.wait(timeout=5.0)
                from core.local_api import ApiResponse
                return ApiResponse(200, {"ok": True})

        with _RelayServerThread(realm_secrets={"personal": "s"}, request_timeout=10.0) as srv:
            client = RelayClient(relay_url=srv.base_url, realm="personal", secret="s", api=BlockingApi())
            client.start()
            result_holder: list[tuple[int, bytes]] = []
            try:
                self.assertTrue(client.wait_connected(timeout=5.0))

                def do_call():
                    st, _h, body = _http_request(srv.base_url, "GET", "/r/personal/api/state", timeout=5.0)
                    result_holder.append((st, body))

                t = threading.Thread(target=do_call)
                t.start()
                self.assertTrue(entered.wait(timeout=3.0))
                client.stop()
                t.join(timeout=3.0)
                self.assertEqual(len(result_holder), 1)
                self.assertEqual(result_holder[0][0], 503)
            finally:
                release.set()
                client.stop()

    def test_client_reconnects_after_relay_restart_and_concurrent_requests_do_not_block(self):
        started_first = threading.Event()
        release_first = threading.Event()

        class ConcurrentApi:
            def handle(self, _method, path, _headers, _body):
                from core.local_api import ApiResponse
                if path.startswith("/slow"):
                    started_first.set()
                    release_first.wait(timeout=5.0)
                    return ApiResponse(200, {"route": "slow"})
                return ApiResponse(200, {"route": "fast"})

        with _RelayServerThread(realm_secrets={"personal": "s"}) as srv:
            client = RelayClient(
                relay_url=srv.base_url,
                realm="personal",
                secret="s",
                api=ConcurrentApi(),
                initial_backoff=0.1,
                max_backoff=0.3,
            )
            client.start()
            try:
                self.assertTrue(client.wait_connected(timeout=5.0))
                slow_res: list[int] = []
                t = threading.Thread(
                    target=lambda: slow_res.append(_http_request(srv.base_url, "GET", "/r/personal/api/slow")[0])
                )
                t.start()
                self.assertTrue(started_first.wait(timeout=3.0))

                # Fast request must complete immediately even while /slow is blocked on a worker thread.
                st_fast, _h, fast_body = _http_request(srv.base_url, "GET", "/r/personal/api/fast", timeout=2.0)
                self.assertEqual(st_fast, 200)
                self.assertEqual(json.loads(fast_body)["route"], "fast")

                release_first.set()
                t.join(timeout=3.0)
                self.assertEqual(slow_res, [200])

                # Force server-side drop of the active WebSocket and verify client reconnects automatically.
                async def drop_ws():
                    sess = srv.server._agents.get("personal")
                    if sess is not None:
                        await sess.ws.close(1012, "restart")

                asyncio.run_coroutine_threadsafe(drop_ws(), srv._loop).result(timeout=3.0)
                deadline = time.monotonic() + 5.0
                reconnected = False
                while time.monotonic() < deadline:
                    st, _h, _b = _http_request(srv.base_url, "GET", "/r/personal/api/fast", timeout=2.0)
                    if st == 200:
                        reconnected = True
                        break
                    time.sleep(0.05)
                self.assertTrue(reconnected)
            finally:
                release_first.set()
                client.stop()


if __name__ == "__main__":
    unittest.main()
