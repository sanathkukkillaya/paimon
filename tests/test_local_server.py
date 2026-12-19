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

    def test_create_local_server_rejects_duplicate_port_bind_on_windows(self):
        api1 = self.build_api(RealmConfig(name="personal", pwa_enabled=True))
        api2 = self.build_api(RealmConfig(name="personal", pwa_enabled=True))
        server1 = create_local_server(api1, port=0)
        try:
            port = server1.server_address[1]
            with self.assertRaises(OSError):
                server2 = create_local_server(api2, port=port)
                server2.server_close()
        finally:
            server1.server_close()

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
                self.assertEqual(
                    response.headers["Content-Security-Policy"],
                    "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self' https: http://127.0.0.1:* http://localhost:*; img-src 'self' data:; manifest-src 'self'; worker-src 'self'",
                )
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
        root = Path(__file__).resolve().parent.parent
        legacy_source = (root / "ui" / "pwa" / "app.js").read_text(encoding="utf-8")
        self.assertIn('notice.textContent = info.notice || ""', legacy_source)
        self.assertIn('link.textContent = item.name', legacy_source)
        self.assertIn('$("realm-banner").textContent = `${label} REALM`', legacy_source)
        self.assertIn('element("p", "message-body", String(item.content || ""))', legacy_source)
        self.assertIn('element("h3", "proposal-text", String(item.text || ""))', legacy_source)
        self.assertNotIn("innerHTML", legacy_source)

        frontend_files = list((root / "frontend" / "src").rglob("*.ts")) + list(
            (root / "frontend" / "src").rglob("*.tsx")
        )
        self.assertTrue(frontend_files)
        for path in frontend_files:
            content = path.read_text(encoding="utf-8")
            self.assertNotIn("innerHTML", content, msg=f"Unsafe innerHTML in {path}")
            self.assertNotIn("dangerouslySetInnerHTML", content, msg=f"Unsafe dangerouslySetInnerHTML in {path}")
            self.assertNotIn("eval(", content, msg=f"Unsafe eval in {path}")
            self.assertNotIn("new Function", content, msg=f"Unsafe Function constructor in {path}")
        markdown_src = (root / "frontend" / "src" / "components" / "MarkdownMessage.tsx").read_text(encoding="utf-8")
        self.assertIn(r"/^https?:\/\//i.test(href)", markdown_src)

    def test_dist_pwa_assets_served_with_strict_csp_and_mime_types(self):
        api = self.build_api(RealmConfig(name="personal", pwa_enabled=True))
        server = create_local_server(api, port=0, rate_limit=20)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        expected_csp = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self' https: http://127.0.0.1:* http://localhost:*; "
            "img-src 'self' data:; manifest-src 'self'; worker-src 'self'"
        )
        try:
            with urllib.request.urlopen(base + "/", timeout=3) as resp:
                html = resp.read().decode("utf-8")
                self.assertIn("text/html", resp.headers["Content-Type"])
                self.assertEqual(resp.headers["Content-Security-Policy"], expected_csp)
                self.assertEqual(resp.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(resp.headers["X-Frame-Options"], "DENY")
                self.assertIn('/assets/app.js', html)
                self.assertIn('/assets/app.css', html)
                self.assertNotIn("<style", html.lower())
                self.assertNotRegex(html.lower(), r"<script(?![^>]*src=)")

            with urllib.request.urlopen(base + "/assets/app.js", timeout=3) as resp:
                js_body = resp.read()
                self.assertIn("application/javascript", resp.headers["Content-Type"])
                self.assertEqual(resp.headers["Content-Security-Policy"], expected_csp)
                self.assertGreater(len(js_body), 1000)

            with urllib.request.urlopen(base + "/assets/app.css", timeout=3) as resp:
                css_body = resp.read()
                self.assertIn("text/css", resp.headers["Content-Type"])
                self.assertEqual(resp.headers["Content-Security-Policy"], expected_csp)
                self.assertGreater(len(css_body), 500)

            with urllib.request.urlopen(base + "/sw.js", timeout=3) as resp:
                sw_body = resp.read().decode("utf-8")
                self.assertIn("application/javascript", resp.headers["Content-Type"])
                self.assertIn("/assets/app.js", sw_body)
                self.assertIn("/assets/app.css", sw_body)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_sessions_endpoints_audit_metadata_only(self):
        api = self.build_api(RealmConfig(name="personal", pwa_enabled=True))
        server = create_local_server(api, port=0, rate_limit=20)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            create_req = urllib.request.Request(
                base + "/api/sessions",
                data=json.dumps({"session_id": "sess-audit-1", "title": "secret-session-title"}).encode("utf-8"),
                headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(create_req, timeout=3) as resp:
                created = json.loads(resp.read())
            self.assertEqual(created["session"]["id"], "sess-audit-1")

            rename_req = urllib.request.Request(
                base + "/api/sessions/sess-audit-1/rename",
                data=json.dumps({"title": "renamed-secret-title"}).encode("utf-8"),
                headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(rename_req, timeout=3) as resp:
                renamed = json.loads(resp.read())
            self.assertEqual(renamed["session"]["title"], "renamed-secret-title")

            delete_req = urllib.request.Request(
                base + "/api/sessions/sess-audit-1/delete",
                data=b"{}",
                headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(delete_req, timeout=3) as resp:
                deleted = json.loads(resp.read())
            self.assertTrue(deleted["ok"])

            audit = ((self.root / "ledger.json").parent / "audit.jsonl").read_text(encoding="utf-8")
            self.assertIn("/api/sessions", audit)
            self.assertNotIn("secret-session-title", audit)
            self.assertNotIn("renamed-secret-title", audit)
            self.assertNotIn("sess-audit-1", audit)
            self.assertNotIn("secret", audit)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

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

    def test_reminders_and_skill_proposals_endpoints_audit_metadata_only(self):
        from core.skill_proposals import SkillProposalStore

        managed = build_managed_worker(
            memory_dir=self.root / "memory",
            ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json",
            llm=FakeLLM([final("done")]),
        )
        realm_cfg = RealmConfig(
            name="personal",
            env_file=self.root / ".env.personal",
            data_dir=self.root / "data",
            skills_dir=self.root / "realm_skills",
            pwa_enabled=True,
        )
        proposal = SkillProposalStore(
            managed.memory.dir / "skill_proposals.json",
            skills_dir=realm_cfg.skills_dir,
        ).propose("Sensitive Skill", "sensitive-skill-desc", "sensitive-skill-instructions")
        api = LocalPaimonApi(managed.worker, token="secret", realm_config=realm_cfg)
        server = create_local_server(api, port=0, rate_limit=20)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            rem_req = urllib.request.Request(
                base + "/api/reminders",
                data=json.dumps({"title": "sensitive-reminder-title", "due_at": "+15m"}).encode("utf-8"),
                headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(rem_req, timeout=3) as resp:
                rem_created = json.loads(resp.read())
            self.assertTrue(rem_created["ok"])

            skill_req = urllib.request.Request(
                base + f"/api/skills/proposals/{proposal['id']}",
                data=json.dumps({"approved": True}).encode("utf-8"),
                headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(skill_req, timeout=3) as resp:
                skill_decided = json.loads(resp.read())
            self.assertEqual(skill_decided["proposal"]["status"], "installed")

            audit = ((self.root / "ledger.json").parent / "audit.jsonl").read_text(encoding="utf-8")
            self.assertIn("/api/reminders", audit)
            self.assertIn("/api/skills", audit)
            self.assertNotIn("sensitive-reminder-title", audit)
            self.assertNotIn("sensitive-skill-desc", audit)
            self.assertNotIn("sensitive-skill-instructions", audit)
            self.assertNotIn(proposal["id"], audit)
            self.assertNotIn("secret", audit)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_cors_allows_configured_origins_and_rejects_unlisted_origins(self):
        from celestia.tokens import FilePairingCodeStore, FileTokenStore

        managed = build_managed_worker(
            memory_dir=self.root / "memory",
            ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json",
            llm=FakeLLM([final("done")]),
        )
        realm_cfg = RealmConfig(
            name="personal",
            realm_id="realm-cors-1",
            pwa_enabled=True,
            allowed_origins=("https://shell.example.com", "http://127.0.0.1:4173"),
        )
        api = LocalPaimonApi(
            managed.worker,
            token="secret",
            realm_config=realm_cfg,
            token_store=FileTokenStore(self.root / "tokens.json"),
            pairing_store=FilePairingCodeStore(self.root / "pairing_codes.json"),
        )
        server = create_local_server(api, port=0, rate_limit=20)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            # Preflight from allowed origin succeeds with CORS headers
            preflight_ok = urllib.request.Request(
                base + "/api/pair",
                headers={
                    "Origin": "https://shell.example.com",
                    "Access-Control-Request-Method": "POST",
                },
                method="OPTIONS",
            )
            with urllib.request.urlopen(preflight_ok, timeout=3) as resp:
                self.assertEqual(resp.status, 204)
                self.assertEqual(resp.headers["Access-Control-Allow-Origin"], "https://shell.example.com")
                self.assertIn("DELETE", resp.headers["Access-Control-Allow-Methods"])
                self.assertIn("Authorization", resp.headers["Access-Control-Allow-Headers"])

            # Preflight from unlisted origin is rejected with 403
            preflight_bad = urllib.request.Request(
                base + "/api/pair",
                headers={
                    "Origin": "https://evil.example.com",
                    "Access-Control-Request-Method": "POST",
                },
                method="OPTIONS",
            )
            with self.assertRaises(urllib.error.HTTPError) as denied:
                urllib.request.urlopen(preflight_bad, timeout=3)
            self.assertEqual(denied.exception.code, 405)
            denied.exception.close()

            # Unauthenticated GET /api/info includes ACAO for allowed origin only
            info_ok = urllib.request.Request(
                base + "/api/info",
                headers={"Origin": "https://shell.example.com"},
            )
            with urllib.request.urlopen(info_ok, timeout=3) as resp:
                self.assertEqual(resp.headers["Access-Control-Allow-Origin"], "https://shell.example.com")
                self.assertEqual(json.loads(resp.read())["realm_id"], "realm-cors-1")

            info_bad = urllib.request.Request(
                base + "/api/info",
                headers={"Origin": "https://evil.example.com"},
            )
            with urllib.request.urlopen(info_bad, timeout=3) as resp:
                self.assertIsNone(resp.headers.get("Access-Control-Allow-Origin"))

            # Authenticated DELETE /api/devices/:id works over HTTP for allowed origin
            pair_req = urllib.request.Request(
                base + "/api/pair",
                data=json.dumps({"bootstrap_token": "secret", "label": "CORS Browser"}).encode("utf-8"),
                headers={"Origin": "https://shell.example.com", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(pair_req, timeout=3) as resp:
                self.assertEqual(resp.headers["Access-Control-Allow-Origin"], "https://shell.example.com")
                paired = json.loads(resp.read())
            dev_id = paired["device"]["id"]
            dev_tok = paired["token"]

            del_req = urllib.request.Request(
                base + f"/api/devices/{dev_id}",
                headers={"Origin": "https://shell.example.com", "Authorization": f"Bearer {dev_tok}"},
                method="DELETE",
            )
            with urllib.request.urlopen(del_req, timeout=3) as resp:
                self.assertEqual(resp.headers["Access-Control-Allow-Origin"], "https://shell.example.com")
                self.assertTrue(json.loads(resp.read())["device"]["revoked"])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
