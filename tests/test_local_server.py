import json
import threading
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.local_api import LocalPaimonApi  # noqa: E402
from core.local_server import _request_peer, create_local_server, dispatch_http, validate_loopback_bind  # noqa: E402
from core.managed_worker import build_managed_worker  # noqa: E402
from celestia.realm import RealmConfig  # noqa: E402


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)

    def get_response(self, _messages):
        return self.replies.pop(0)

    def stream_response(self, messages):
        yield self.get_response(messages)


def final(text):
    return json.dumps({"action": "final", "answer": text})


class LocalServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def build_api(self, realm_config=None):
        managed = build_managed_worker(
            memory_dir=self.root / "memory",
            ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json",
            llm=FakeLLM([final("done")]),
        )
        return LocalPaimonApi(managed.worker, token="secret", realm_config=realm_config)

    def test_validate_loopback_bind_rejects_wildcard(self):
        with self.assertRaises(ValueError):
            validate_loopback_bind("0.0.0.0")

    def test_private_proxy_identity_scopes_rate_limits_and_audit(self):
        self.assertEqual(
            _request_peer({"tailscale-user-login": "creator@example.com"}, ("127.0.0.1", 1234)),
            "tailscale:creator@example.com",
        )
        self.assertEqual(
            _request_peer({"Tailscale-User-Login": "spoofed@example.com"}, ("192.168.1.5", 1234)),
            "192.168.1.5",
        )
        self.assertEqual(_request_peer({}, ("127.0.0.1", 1234)), "127.0.0.1")
        self.assertEqual(
            _request_peer({"X-Forwarded-For": "192.168.1.5, 127.0.0.1"}, ("127.0.0.1", 1234)),
            "proxy:192.168.1.5",
        )
        self.assertEqual(
            _request_peer({"X-Forwarded-For": "spoofed@example.com"}, ("192.168.1.5", 1234)),
            "192.168.1.5",
        )

    def test_cloudflare_connecting_ip_keys_rate_limits_and_wins_over_forwarded_for(self):
        self.assertEqual(
            _request_peer({"CF-Connecting-IP": "203.0.113.42"}, ("127.0.0.1", 1234)),
            "cloudflare:203.0.113.42",
        )
        # Cloudflare's own header takes precedence over spoofable X-Forwarded-For.
        self.assertEqual(
            _request_peer(
                {"CF-Connecting-IP": "203.0.113.42", "X-Forwarded-For": "1.2.3.4"},
                ("127.0.0.1", 1234),
            ),
            "cloudflare:203.0.113.42",
        )
        # Untrusted from outside the loopback tunnel.
        self.assertEqual(
            _request_peer({"CF-Connecting-IP": "203.0.113.42"}, ("192.168.1.5", 1234)),
            "192.168.1.5",
        )

    def test_dispatch_http_routes_to_local_api(self):
        status, payload = dispatch_http(
            self.build_api(),
            "POST",
            "/tasks",
            headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
            body=json.dumps({"task_id": "task-1", "prompt": "hello"}),
        )
        body = json.loads(payload.decode("utf-8"))

        self.assertEqual(status, 200)
        self.assertEqual(body["task"]["state"], "complete")

    def test_opt_in_pwa_is_same_origin_rate_limited_and_audited(self):
        managed = build_managed_worker(
            memory_dir=self.root / "memory", ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json", llm=FakeLLM([final("done")]),
        )
        api = LocalPaimonApi(
            managed.worker, token="secret",
            realm_config=RealmConfig(name="personal", pwa_enabled=True, private_transport_enabled=False),
        )
        server = create_local_server(api, port=0, rate_limit=1)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with urllib.request.urlopen(base + "/", timeout=3) as response:
                self.assertIn("text/html", response.headers["Content-Type"])
                self.assertIn("Content-Security-Policy", response.headers)
            request = urllib.request.Request(base + "/api/realm", headers={"Authorization": "Bearer secret"})
            with urllib.request.urlopen(request, timeout=3) as response:
                self.assertEqual(json.loads(response.read())["realm"], "personal")
            with self.assertRaises(urllib.error.HTTPError) as limited:
                urllib.request.urlopen(request, timeout=3)
            self.assertEqual(limited.exception.code, 429)
            audit = (self.root / "ledger.json").parent / "audit.jsonl"
            self.assertTrue(audit.is_file())
            self.assertNotIn("secret", audit.read_text(encoding="utf-8"))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_pwa_assets_require_realm_opt_in(self):
        managed = build_managed_worker(
            memory_dir=self.root / "memory", ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json", llm=FakeLLM([final("done")]),
        )
        api = LocalPaimonApi(managed.worker, token="secret", realm_config=RealmConfig(name="personal"))
        server = create_local_server(api, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with self.assertRaises(urllib.error.HTTPError) as disabled:
                urllib.request.urlopen(f"http://127.0.0.1:{server.server_address[1]}/", timeout=3)
            self.assertEqual(disabled.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_realm_manifest_and_icon_are_rendered_from_validated_config(self):
        config = RealmConfig(
            name="office", label="Office & Work", color="#b3261e",
            links=(), notice='"quoted" <script>alert(1)</script>',
            pwa_enabled=True,
        )
        api = self.build_api(config)
        server = create_local_server(api, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with urllib.request.urlopen(base + "/manifest.webmanifest", timeout=3) as response:
                manifest = json.loads(response.read())
                self.assertEqual(response.headers["Content-Security-Policy"], "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; manifest-src 'self'; worker-src 'self'")
            with urllib.request.urlopen(base + "/icon.svg", timeout=3) as response:
                icon = response.read().decode("utf-8")
            self.assertEqual(manifest["name"], "Paimon · Office & Work")
            self.assertEqual(manifest["theme_color"], "#b3261e")
            self.assertIn('fill="#b3261e"', icon)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_ui_uses_text_content_for_untrusted_realm_labels_links_and_notice(self):
        source = (Path(__file__).resolve().parent.parent / "ui" / "pwa" / "app.js").read_text(encoding="utf-8")
        self.assertIn('notice.textContent = info.notice || ""', source)
        self.assertIn('link.textContent = item.name', source)
        self.assertIn('$("realm-banner").textContent = `${label} REALM`', source)
        self.assertIn('element("p", "message-body", String(item.content || ""))', source)
        self.assertIn('element("h3", "proposal-text", String(item.text || ""))', source)
        self.assertNotIn("innerHTML", source)

    def test_fact_proposals_endpoints_audit_metadata_only(self):
        managed = build_managed_worker(
            memory_dir=self.root / "memory",
            ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json",
            llm=FakeLLM([final("done")]),
        )
        proposal = managed.memory.propose_fact("sensitive-fact-proposal-payload")
        api = LocalPaimonApi(
            managed.worker,
            token="secret",
            realm_config=RealmConfig(name="personal", pwa_enabled=True),
        )
        server = create_local_server(api, port=0, rate_limit=10)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            get_req = urllib.request.Request(
                base + "/api/facts/proposals",
                headers={"Authorization": "Bearer secret"},
            )
            with urllib.request.urlopen(get_req, timeout=3) as resp:
                listed = json.loads(resp.read())
            self.assertEqual(len(listed["proposals"]), 1)

            post_req = urllib.request.Request(
                base + f"/api/facts/proposals/{proposal['id']}",
                data=json.dumps({"approved": True}).encode("utf-8"),
                headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(post_req, timeout=3) as resp:
                decided = json.loads(resp.read())
            self.assertTrue(decided["ok"])
            self.assertIn("sensitive-fact-proposal-payload", managed.memory.facts())

            audit = ((self.root / "ledger.json").parent / "audit.jsonl").read_text(encoding="utf-8")
            self.assertIn("/api/facts", audit)
            self.assertNotIn("sensitive-fact-proposal-payload", audit)
            self.assertNotIn("secret", audit)

            all_req = urllib.request.Request(
                base + "/api/facts/proposals?status=all",
                headers={"Authorization": "Bearer secret"},
            )
            with urllib.request.urlopen(all_req, timeout=3) as resp:
                all_listed = json.loads(resp.read())
            self.assertEqual(len(all_listed["proposals"]), 1)
            self.assertEqual(all_listed["proposals"][0]["status"], "approved")

            state_req = urllib.request.Request(
                base + "/api/state",
                headers={"Authorization": "Bearer secret"},
            )
            with urllib.request.urlopen(state_req, timeout=3) as resp:
                state_payload = json.loads(resp.read())
            self.assertEqual(state_payload["facts"], ["sensitive-fact-proposal-payload"])
            self.assertEqual(state_payload["proposals"], [])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_conversation_endpoint_audits_metadata_only(self):
        managed = build_managed_worker(
            memory_dir=self.root / "memory",
            ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json",
            llm=FakeLLM([final("secret-assistant-reply")]),
        )
        managed.memory.add("user", "sensitive-user-prompt")
        managed.memory.add("assistant", "secret-assistant-reply")
        api = LocalPaimonApi(
            managed.worker,
            token="secret",
            realm_config=RealmConfig(name="personal", pwa_enabled=True),
        )
        server = create_local_server(api, port=0, rate_limit=10)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            req = urllib.request.Request(base + "/api/conversation", headers={"Authorization": "Bearer secret"})
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read())
            self.assertEqual(len(data["messages"]), 2)
            audit = ((self.root / "ledger.json").parent / "audit.jsonl").read_text(encoding="utf-8")
            self.assertIn("/api/conversation", audit)
            self.assertNotIn("sensitive-user-prompt", audit)
            self.assertNotIn("secret-assistant-reply", audit)
            self.assertNotIn("secret", audit)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
