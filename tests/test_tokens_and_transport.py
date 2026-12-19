import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.realm import RealmConfig, RealmValidationError, parse_allowed_origins  # noqa: E402
from celestia.tokens import FilePairingCodeStore, FileTokenStore, PAIRING_CODE_PREFIX, TOKEN_PREFIX  # noqa: E402
from celestia.transport import (  # noqa: E402
    CloudflareNamedTunnelConfig,
    TailscaleServeConfig,
    TransportValidationError,
    render_cloudflare_tunnel_config,
    render_tailscale_serve_commands,
    validate_cloudflare_tunnel_yaml,
    validate_loopback_upstream,
    validate_realm_transport_env,
    validate_stable_hostname,
)
from core.local_api import LocalPaimonApi  # noqa: E402
from core.local_server import create_local_server  # noqa: E402
from core.managed_worker import build_managed_worker  # noqa: E402
from core.realm_launcher import build_local_realm_api, build_realm_host_config  # noqa: E402
import pwa_server  # noqa: E402


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)

    def get_response(self, _messages):
        return self.replies.pop(0)

    def stream_response(self, messages):
        yield self.get_response(messages)


def final(text):
    return json.dumps({"action": "final", "answer": text})


class DeviceTokenStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = FileTokenStore(self.root / "tokens.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_issue_stores_only_salted_hash_and_verifies_constant_time(self):
        issued = self.store.issue("Pixel 9", expiry_days=30)
        self.assertTrue(issued.token.startswith(TOKEN_PREFIX))
        self.assertEqual(issued.record.label, "Pixel 9")
        self.assertIsNone(issued.record.last_used_at)
        self.assertIsNotNone(issued.record.expires_at)
        self.assertIsNone(issued.record.revoked_at)

        raw_disk = self.store.path.read_text(encoding="utf-8")
        self.assertNotIn(issued.token, raw_disk)
        self.assertIn(issued.record.token_hash, raw_disk)

        with patch("celestia.tokens.hmac.compare_digest", wraps=__import__("hmac").compare_digest) as spy:
            verified = self.store.verify(issued.token)
            self.assertIsNotNone(verified)
            self.assertEqual(verified.id, issued.record.id)
            self.assertIsNotNone(verified.last_used_at)
            self.assertGreaterEqual(spy.call_count, 1)

        self.assertIsNone(self.store.verify(issued.token + "x"))
        self.assertIsNone(self.store.verify(""))

    def test_revocation_and_expiry_block_verification_and_preserve_metadata(self):
        active = self.store.issue("Work iPad")
        short = self.store.issue("Temp Browser", expiry_seconds=60)

        ok, revoked_rec, _msg = self.store.revoke(active.record.id)
        self.assertTrue(ok)
        self.assertIsNotNone(revoked_rec.revoked_at)
        self.assertIsNone(self.store.verify(active.token))

        ok_again, _, _ = self.store.revoke(active.record.id)
        self.assertFalse(ok_again)

        future = datetime.now(timezone.utc) + timedelta(seconds=120)
        self.assertIsNone(self.store.verify(short.token, at=future))

        self.assertEqual([r.id for r in self.store.list(status="revoked")], [active.record.id])
        self.assertEqual([r.id for r in self.store.list(status="expired", at=future)], [short.record.id])
        self.assertEqual(self.store.list(status="active", at=future), [])

        public = revoked_rec.to_public_dict()
        self.assertNotIn("salt", public)
        self.assertNotIn("token_hash", public)
        self.assertTrue(public["revoked"])
        self.assertFalse(public["active"])

    def test_rejects_invalid_labels_and_invalid_expiry(self):
        for bad_label in ("", "   ", "x" * 81, "bad\nlabel"):
            with self.subTest(bad_label=bad_label), self.assertRaises(ValueError):
                self.store.issue(bad_label)

        with self.assertRaises(ValueError):
            self.store.issue("Phone", expiry_days=0)
        with self.assertRaises(ValueError):
            self.store.issue("Phone", expiry_days=7, expiry_seconds=60)
        with self.assertRaises(ValueError):
            self.store.issue("Phone", expires_at="2000-01-01T00:00:00+00:00")


class DeviceTokenApiAndAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def build_api(self, bootstrap_token="boot-tok"):
        managed = build_managed_worker(
            memory_dir=self.root / "memory",
            ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json",
            llm=FakeLLM([final("done"), final("done-2")]),
        )
        store = FileTokenStore(self.root / "tokens.json")
        api = LocalPaimonApi(
            managed.worker,
            token=bootstrap_token,
            realm_config=RealmConfig(name="personal", pwa_enabled=True),
            token_store=store,
        )
        return api, store

    @staticmethod
    def _auth_header(token_value: str) -> dict[str, str]:
        return {"Authorization": "Bearer " + token_value}

    def test_bootstrap_token_and_per_device_token_lifecycle(self):
        api, store = self.build_api()
        boot_headers = self._auth_header("boot-tok")

        # Unauthenticated requests fail closed.
        self.assertEqual(api.handle("GET", "/tokens", headers={}).status, 401)
        self.assertEqual(
            api.handle("POST", "/tokens", headers={}, body=json.dumps({"label": "Phone"})).status,
            401,
        )

        # Bootstrap PAIMON_API_TOKEN fallback works and issues a device token.
        issued_resp = api.handle(
            "POST",
            "/tokens",
            headers=boot_headers,
            body=json.dumps({"label": "Pixel 9", "expiry_days": 14}),
        )
        self.assertEqual(issued_resp.status, 200)
        self.assertEqual(issued_resp.auth_kind, "bootstrap")
        device_secret = issued_resp.body["token"]
        device_id = issued_resp.body["device"]["id"]
        self.assertTrue(device_secret.startswith(TOKEN_PREFIX))

        # Issued device token authenticates normal API routes and token listing.
        realm_resp = api.handle("GET", "/realm", headers=self._auth_header(device_secret))
        self.assertEqual(realm_resp.status, 200)
        self.assertEqual(realm_resp.auth_kind, "device")
        self.assertEqual(realm_resp.token_id, device_id)

        listed = api.handle("GET", "/tokens", headers=self._auth_header(device_secret))
        self.assertEqual(listed.status, 200)
        self.assertEqual(listed.body["auth_kind"], "device")
        self.assertEqual(listed.body["current_token_id"], device_id)
        self.assertEqual(len(listed.body["tokens"]), 1)
        self.assertNotIn("token", listed.body["tokens"][0])
        self.assertNotIn("token_hash", listed.body["tokens"][0])
        self.assertNotIn("salt", listed.body["tokens"][0])
        self.assertIsNotNone(listed.body["tokens"][0]["last_used_at"])

        # Revoking the device token immediately rejects it while bootstrap still works.
        revoked = api.handle(
            "POST",
            f"/tokens/{device_id}/revoke",
            headers=boot_headers,
            body=b"{}",
        )
        self.assertEqual(revoked.status, 200)
        self.assertTrue(revoked.body["ok"])
        self.assertTrue(revoked.body["device"]["revoked"])

        self.assertEqual(
            api.handle("GET", "/realm", headers=self._auth_header(device_secret)).status,
            401,
        )
        self.assertEqual(
            api.handle("GET", "/realm", headers=boot_headers).status,
            200,
        )
        self.assertIsNotNone(store.get(device_id).revoked_at)

    def test_device_token_only_mode_without_bootstrap_token(self):
        api, store = self.build_api(bootstrap_token="")
        issued = store.issue("Only Phone")

        self.assertEqual(api.handle("GET", "/realm", headers=self._auth_header("")).status, 401)
        ok = api.handle("GET", "/realm", headers=self._auth_header(issued.token))
        self.assertEqual(ok.status, 200)
        self.assertEqual(ok.token_id, issued.record.id)

    def test_realm_launcher_wires_realm_scoped_tokens_json(self):
        config = build_realm_host_config(root=self.root, realm_name="personal", api_token="boot-tok")
        api = build_local_realm_api(config, llm=FakeLLM([final("ok")]))
        resp = api.handle(
            "POST",
            "/tokens",
            headers=self._auth_header("boot-tok"),
            body=json.dumps({"label": "Phone"}),
        )
        self.assertEqual(resp.status, 200)
        expected_path = self.root / "data" / "realms" / "personal" / "tokens.json"
        self.assertTrue(expected_path.is_file())
        self.assertNotIn(resp.body["token"], expected_path.read_text(encoding="utf-8"))

    def test_http_server_audits_token_metadata_without_leaking_secrets(self):
        api, _store = self.build_api()
        boot_headers = self._auth_header("boot-tok")
        server = create_local_server(api, port=0, rate_limit=20)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            issue_req = urllib.request.Request(
                base + "/api/tokens",
                data=json.dumps({"label": "Pixel 9"}).encode("utf-8"),
                headers={**boot_headers, "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(issue_req, timeout=3) as resp:
                issued = json.loads(resp.read())
            device_secret = issued["token"]
            device_id = issued["device"]["id"]

            realm_req = urllib.request.Request(
                base + "/api/realm",
                headers=self._auth_header(device_secret),
            )
            with urllib.request.urlopen(realm_req, timeout=3) as resp:
                self.assertEqual(json.loads(resp.read())["realm"], "personal")

            revoke_req = urllib.request.Request(
                base + f"/api/tokens/{device_id}/revoke",
                data=b"{}",
                headers={**boot_headers, "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(revoke_req, timeout=3) as resp:
                self.assertTrue(json.loads(resp.read())["ok"])

            with self.assertRaises(urllib.error.HTTPError) as denied:
                urllib.request.urlopen(realm_req, timeout=3)
            self.assertEqual(denied.exception.code, 401)
            denied.exception.close()

            audit_path = self.root / "audit.jsonl"
            audit_text = audit_path.read_text(encoding="utf-8")
            self.assertNotIn("boot-tok", audit_text)
            self.assertNotIn(device_secret, audit_text)
            self.assertIn("/api/tokens", audit_text)

            records = [json.loads(line) for line in audit_text.splitlines() if line.strip()]
            device_records = [r for r in records if r.get("auth") == "device" and r.get("status") == 200]
            self.assertEqual(len(device_records), 1)
            self.assertEqual(device_records[0]["token_id"], device_id)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_pwa_server_tokens_cli_issue_list_and_revoke(self):
        from io import StringIO

        out = StringIO()
        with patch("sys.stdout", out):
            rc = pwa_server.main([
                "tokens", "issue", "--realm", "personal", "--label", "CLI Phone",
                "--expires-days", "7", "--root", str(self.root), "--json",
            ])
        self.assertEqual(rc, 0)
        issued = json.loads(out.getvalue())
        self.assertTrue(issued["token"].startswith(TOKEN_PREFIX))
        device_id = issued["device"]["id"]

        out = StringIO()
        with patch("sys.stdout", out):
            rc = pwa_server.main(["tokens", "list", "--realm", "personal", "--root", str(self.root), "--json"])
        self.assertEqual(rc, 0)
        listed = json.loads(out.getvalue())
        self.assertEqual([t["id"] for t in listed["tokens"]], [device_id])
        self.assertNotIn("token", listed["tokens"][0])

        out = StringIO()
        with patch("sys.stdout", out):
            rc = pwa_server.main([
                "tokens", "revoke", "--realm", "personal", "--id", device_id,
                "--root", str(self.root), "--json",
            ])
        self.assertEqual(rc, 0)
        revoked = json.loads(out.getvalue())
        self.assertTrue(revoked["ok"])
        self.assertTrue(revoked["device"]["revoked"])


class StableTransportValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_loopback_upstream_invariant(self):
        self.assertEqual(validate_loopback_upstream("127.0.0.1", 8765), "http://127.0.0.1:8765")
        self.assertEqual(validate_loopback_upstream("::1", 8765), "http://[::1]:8765")
        for bad_host in ("0.0.0.0", "192.168.1.20", "10.0.0.5", "example.com"):
            with self.subTest(bad_host=bad_host), self.assertRaises(TransportValidationError):
                validate_loopback_upstream(bad_host, 8765)

    def test_stable_hostname_rejects_quick_tunnels_ips_and_urls(self):
        self.assertEqual(validate_stable_hostname("Paimon.Example.COM."), "paimon.example.com")
        for bad in (
            "random-words.trycloudflare.com",
            "https://paimon.example.com",
            "paimon.example.com:8443",
            "paimon.example.com/path",
            "127.0.0.1",
            "localhost",
            "singlelabel",
        ):
            with self.subTest(bad=bad), self.assertRaises(TransportValidationError):
                validate_stable_hostname(bad)

    def test_cloudflare_named_tunnel_render_and_yaml_validation(self):
        rendered = render_cloudflare_tunnel_config(
            CloudflareNamedTunnelConfig(
                realm="personal",
                tunnel_name="paimon-personal",
                hostname="paimon.example.com",
                port=8765,
                credentials_file=r"C:\Users\creator\.cloudflared\abc.json",
            )
        )
        parsed = validate_cloudflare_tunnel_yaml(rendered)
        self.assertEqual(parsed["tunnel"], "paimon-personal")
        self.assertEqual(parsed["hostname"], "paimon.example.com")
        self.assertEqual(parsed["upstream"], "http://127.0.0.1:8765")

        # Reject non-loopback upstream or missing 404 catch-all.
        with self.assertRaises(TransportValidationError):
            validate_cloudflare_tunnel_yaml(
                "tunnel: t1\ningress:\n  - hostname: paimon.example.com\n    service: http://0.0.0.0:8765\n  - service: http_status:404\n"
            )
        with self.assertRaises(TransportValidationError):
            validate_cloudflare_tunnel_yaml(
                "tunnel: t1\ningress:\n  - hostname: paimon.example.com\n    service: http://127.0.0.1:8765\n"
            )

    def test_tailscale_serve_commands_forbid_funnel_and_require_ts_net(self):
        plan = render_tailscale_serve_commands(
            TailscaleServeConfig(realm="personal", hostname="laptop.tail1234.ts.net", port=8765)
        )
        self.assertEqual(plan["public_url"], "https://laptop.tail1234.ts.net/")
        self.assertEqual(plan["start_argv"], ["tailscale", "serve", "--https=443", "--bg", "http://127.0.0.1:8765"])
        self.assertEqual(plan["stop_argv"], ["tailscale", "serve", "--https=443", "off"])

        with self.assertRaises(TransportValidationError):
            render_tailscale_serve_commands(
                TailscaleServeConfig(realm="personal", hostname="laptop.tail1234.ts.net", funnel=True)
            )
        with self.assertRaises(TransportValidationError):
            render_tailscale_serve_commands(
                TailscaleServeConfig(realm="personal", hostname="paimon.example.com")
            )

    def test_validate_realm_transport_env_checks_loopback_auth_and_stable_links(self):
        tokens_path = self.root / "tokens.json"
        FileTokenStore(tokens_path).issue("Phone")

        ok = validate_realm_transport_env(
            "personal",
            {
                "PAIMON_PWA_ENABLED": "true",
                "PAIMON_TOKEN_AUTH_ENABLED": "true",
                "PAIMON_API_PORT": "8765",
                "PAIMON_REALM_LINKS": "office=https://office.example.com/",
            },
            tokens_path=tokens_path,
            require_stable_links=True,
        )
        self.assertEqual(ok["upstream"], "http://127.0.0.1:8765")
        self.assertEqual(ok["active_device_tokens"], 1)

        with self.assertRaises(TransportValidationError):
            validate_realm_transport_env(
                "personal",
                {
                    "PAIMON_PWA_ENABLED": "true",
                    "PAIMON_TOKEN_AUTH_ENABLED": "true",
                    "PAIMON_API_BIND_HOST": "0.0.0.0",
                    "PAIMON_API_TOKEN": "boot",
                },
            )

        with self.assertRaises(TransportValidationError):
            validate_realm_transport_env(
                "personal",
                {
                    "PAIMON_PWA_ENABLED": "true",
                    "PAIMON_TOKEN_AUTH_ENABLED": "true",
                    "PAIMON_API_TOKEN": "boot",
                    "PAIMON_REALM_LINKS": "office=https://ephemeral-words.trycloudflare.com/",
                },
                require_stable_links=True,
            )

    def test_pairing_code_store_and_allowed_origins_validation(self):
        pair_store = FilePairingCodeStore(self.root / "pairing_codes.json")
        issued = pair_store.create("Phone B", ttl_seconds=120, expiry_days=30)
        self.assertTrue(issued.code.startswith(PAIRING_CODE_PREFIX))
        raw_disk = pair_store.path.read_text(encoding="utf-8")
        self.assertNotIn(issued.code, raw_disk)

        consumed = pair_store.consume(issued.code)
        self.assertIsNotNone(consumed)
        self.assertEqual(consumed.label, "Phone B")
        self.assertIsNone(pair_store.consume(issued.code))

        # Allowed origins accept https and loopback http, reject wildcard and plain http remote
        origins = parse_allowed_origins("https://shell.example.com/app, http://127.0.0.1:5173")
        self.assertEqual(origins, ("https://shell.example.com", "http://127.0.0.1:5173"))
        with self.assertRaises(RealmValidationError):
            parse_allowed_origins("*")
        with self.assertRaises(RealmValidationError):
            parse_allowed_origins("http://remote.example.com")

        # CLI tokens pair-code works offline
        from io import StringIO
        out = StringIO()
        with patch("sys.stdout", out):
            rc = pwa_server.main([
                "tokens", "pair-code", "--realm", "personal", "--label", "Phone QR",
                "--ttl-seconds", "180", "--root", str(self.root), "--json",
            ])
        self.assertEqual(rc, 0)
        cli_pair = json.loads(out.getvalue())
        self.assertTrue(cli_pair["code"].startswith(PAIRING_CODE_PREFIX))
        self.assertEqual(cli_pair["pairing"]["label"], "Phone QR")


if __name__ == "__main__":
    unittest.main()
