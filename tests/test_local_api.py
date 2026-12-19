import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.approvals import PENDING  # noqa: E402
from core.local_api import LocalPaimonApi  # noqa: E402
from core.managed_worker import build_managed_worker  # noqa: E402
from celestia.realm import RealmConfig, RealmLink  # noqa: E402


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)

    def get_response(self, _messages):
        return self.replies.pop(0)

    def stream_response(self, messages):
        yield self.get_response(messages)


def tool_call(tool, **args):
    return json.dumps({"action": "tool", "tool": tool, "args": args})


def final(text):
    return json.dumps({"action": "final", "answer": text})


class LocalApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def build_api(self, *replies, realm_config=None):
        managed = build_managed_worker(
            memory_dir=self.root / "memory",
            ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json",
            llm=FakeLLM(replies),
        )
        return LocalPaimonApi(managed.worker, token="secret", realm_config=realm_config), managed

    def auth(self):
        return {"Authorization": "Bearer secret"}

    def test_requires_bearer_token(self):
        api, _ = self.build_api(final("unused"))

        response = api.handle("GET", "/tasks/task-1", headers={})

        self.assertEqual(response.status, 401)

    def test_submit_task_returns_worker_result(self):
        api, managed = self.build_api(final("done"))

        response = api.handle(
            "POST",
            "/tasks",
            headers=self.auth(),
            body=json.dumps({"task_id": "task-1", "prompt": "hello"}),
        )

        self.assertEqual(response.status, 200)
        self.assertEqual(response.body["task"]["state"], "complete")
        self.assertEqual(managed.ledger.get_task("task-1").state, "complete")

    def test_status_and_events_routes(self):
        api, _ = self.build_api(final("done"))
        api.handle(
            "POST",
            "/tasks",
            headers=self.auth(),
            body=json.dumps({"task_id": "task-1", "prompt": "hello"}),
        )

        status = api.handle("GET", "/tasks/task-1", headers=self.auth())
        events = api.handle("GET", "/tasks/task-1/events", headers=self.auth())

        self.assertEqual(status.body["task"]["task_id"], "task-1")
        self.assertTrue(events.body["events"])

    def test_phone_views_identify_realm_list_tasks_and_pending_approvals(self):
        api, managed = self.build_api(tool_call("web_search", query="blocked"), final("waiting"))
        api.handle("POST", "/tasks", headers=self.auth(), body=json.dumps({"task_id": "task-1", "prompt": "search"}))

        realm = api.handle("GET", "/realm", headers=self.auth())
        tasks = api.handle("GET", "/tasks", headers=self.auth())
        approvals = api.handle("GET", "/approvals", headers=self.auth())

        self.assertEqual(realm.body["realm"], "personal")
        self.assertEqual(tasks.body["tasks"][0]["task_id"], "task-1")
        self.assertIn("created_at", tasks.body["tasks"][0])
        self.assertEqual(approvals.body["approvals"][0]["task_id"], "task-1")

    def test_realm_view_returns_identity_links_and_notice_only_after_auth(self):
        config = RealmConfig(
            name="office", label="Office Work", color="#b3261e",
            links=(RealmLink("personal", "https://personal.example/"),),
            notice="This realm runs on office infrastructure.",
        )
        api, _ = self.build_api(final("unused"), realm_config=config)

        denied = api.handle("GET", "/realm", headers={})
        result = api.handle("GET", "/realm", headers=self.auth())

        self.assertEqual(denied.status, 401)
        self.assertEqual(result.body, {
            "realm": "office", "label": "Office Work", "color": "#b3261e",
            "links": [{"name": "personal", "url": "https://personal.example/"}],
            "notice": "This realm runs on office infrastructure.",
        })

    def test_default_realm_identity_has_safe_defaults(self):
        api, _ = self.build_api(final("unused"))
        result = api.handle("GET", "/realm", headers=self.auth())
        self.assertEqual(result.body["realm"], "personal")
        self.assertEqual(result.body["label"], "personal")
        self.assertEqual(result.body["color"], "#1f5fbf")
        self.assertEqual(result.body["links"], [])
        self.assertEqual(result.body["notice"], "")

    def test_cancel_route_cancels_task(self):
        api, managed = self.build_api(final("done"))
        api.handle("POST", "/tasks", headers=self.auth(), body=json.dumps({"task_id": "task-1", "prompt": "hello"}))

        response = api.handle("POST", "/tasks/task-1/cancel", headers=self.auth())

        self.assertEqual(response.body["task"]["state"], "canceled")
        self.assertEqual(managed.ledger.get_task("task-1").state, "canceled")

    def test_approval_decision_route_rejects_pending_call(self):
        api, managed = self.build_api(tool_call("web_search", query="blocked"), final("waiting"))
        api.handle(
            "POST",
            "/tasks",
            headers=self.auth(),
            body=json.dumps({"task_id": "task-1", "prompt": "search"}),
        )
        approval = managed.approval_store.list(status=PENDING)[0]

        response = api.handle(
            "POST",
            f"/approvals/{approval.id}",
            headers=self.auth(),
            body=json.dumps({"task_id": "task-1", "approved": False}),
        )

        self.assertEqual(response.status, 200)
        self.assertEqual(response.body["task"]["state"], "canceled")

    def test_submit_validates_allowed_tools_shape(self):
        api, _ = self.build_api(final("unused"))

        response = api.handle(
            "POST",
            "/tasks",
            headers=self.auth(),
            body=json.dumps({"task_id": "task-1", "prompt": "hello", "allowed_tools": "web_search"}),
        )

        self.assertEqual(response.status, 400)

    def test_conversation_routes_require_auth_return_history_and_reset(self):
        api, managed = self.build_api(final("First reply"), final("Second reply"))
        managed.memory.add_fact("Creator prefers concise answers.")

        denied = api.handle("GET", "/conversation", headers={})
        self.assertEqual(denied.status, 401)
        denied_reset = api.handle("POST", "/conversation/reset", headers={})
        self.assertEqual(denied_reset.status, 401)

        api.handle("POST", "/tasks", headers=self.auth(), body=json.dumps({"task_id": "t1", "prompt": "Hi"}))
        api.handle("POST", "/tasks", headers=self.auth(), body=json.dumps({"task_id": "t2", "prompt": "Again"}))

        conv = api.handle("GET", "/conversation", headers=self.auth())
        self.assertEqual(conv.status, 200)
        self.assertEqual(
            conv.body["messages"],
            [
                {"role": "user", "content": "Hi"},
                {"role": "assistant", "content": "First reply"},
                {"role": "user", "content": "Again"},
                {"role": "assistant", "content": "Second reply"},
            ],
        )

        reset = api.handle("POST", "/conversation/reset", headers=self.auth())
        self.assertEqual(reset.status, 200)
        self.assertEqual(reset.body, {"messages": []})
        self.assertEqual(api.handle("GET", "/conversation", headers=self.auth()).body["messages"], [])
        # Durable facts must survive conversation reset.
        self.assertEqual(managed.memory.facts(), ["Creator prefers concise answers."])

    def test_fact_proposal_routes_require_auth_and_decide_remember_and_forget(self):
        api, managed = self.build_api(final("unused"))
        p_remember = managed.memory.propose_fact("Creator uses Windows 11.", action="remember")
        p_reject = managed.memory.propose_fact("Creator hates Python.", action="remember")

        self.assertEqual(api.handle("GET", "/facts/proposals", headers={}).status, 401)
        self.assertEqual(
            api.handle(
                "POST",
                f"/facts/proposals/{p_remember['id']}",
                headers={},
                body=json.dumps({"approved": True}),
            ).status,
            401,
        )

        listed = api.handle("GET", "/facts/proposals", headers=self.auth())
        self.assertEqual(listed.status, 200)
        self.assertEqual([item["id"] for item in listed.body["proposals"]], [p_remember["id"], p_reject["id"]])

        approved = api.handle(
            "POST",
            f"/facts/proposals/{p_remember['id']}",
            headers=self.auth(),
            body=json.dumps({"approved": True}),
        )
        self.assertEqual(approved.status, 200)
        self.assertTrue(approved.body["ok"])
        self.assertEqual(approved.body["proposal"]["status"], "approved")
        self.assertIn("Creator uses Windows 11.", managed.memory.facts())

        rejected = api.handle(
            "POST",
            f"/facts/proposals/{p_reject['id']}",
            headers=self.auth(),
            body=json.dumps({"approved": False}),
        )
        self.assertEqual(rejected.status, 200)
        self.assertEqual(rejected.body["proposal"]["status"], "rejected")
        self.assertNotIn("Creator hates Python.", managed.memory.facts())

        # Forget proposal removes the approved fact only when approved.
        p_forget = managed.memory.propose_fact("Creator uses Windows 11.", action="forget")
        forgot = api.handle(
            "POST",
            f"/facts/proposals/{p_forget['id']}",
            headers=self.auth(),
            body=json.dumps({"approved": True}),
        )
        self.assertEqual(forgot.status, 200)
        self.assertNotIn("Creator uses Windows 11.", managed.memory.facts())

        # Default GET returns only pending proposals; ?status=all returns decided ones too.
        self.assertEqual(api.handle("GET", "/facts/proposals", headers=self.auth()).body["proposals"], [])
        all_items = api.handle("GET", "/facts/proposals?status=all", headers=self.auth())
        self.assertEqual(all_items.status, 200)
        self.assertEqual(len(all_items.body["proposals"]), 3)

    def test_fact_proposal_routes_validate_input_and_status_errors(self):
        api, managed = self.build_api(final("unused"))
        proposal = managed.memory.propose_fact("Creator drinks tea.")

        bad_status = api.handle("GET", "/facts/proposals?status=bogus", headers=self.auth())
        self.assertEqual(bad_status.status, 400)

        bad_body = api.handle(
            "POST",
            f"/facts/proposals/{proposal['id']}",
            headers=self.auth(),
            body=json.dumps({"approved": "yes"}),
        )
        self.assertEqual(bad_body.status, 400)

        missing = api.handle(
            "POST",
            "/facts/proposals/nonexistent",
            headers=self.auth(),
            body=json.dumps({"approved": True}),
        )
        self.assertEqual(missing.status, 404)

        first = api.handle(
            "POST",
            f"/facts/proposals/{proposal['id']}",
            headers=self.auth(),
            body=json.dumps({"approved": True}),
        )
        self.assertEqual(first.status, 200)
        duplicate = api.handle(
            "POST",
            f"/facts/proposals/{proposal['id']}",
            headers=self.auth(),
            body=json.dumps({"approved": False}),
        )
        self.assertEqual(duplicate.status, 409)

    def test_state_and_facts_routes_consolidate_realm_views(self):
        api, managed = self.build_api(final("Hello creator!"))
        managed.memory.add_fact("Creator uses Neovim.")
        proposal = managed.memory.propose_fact("Creator likes dark mode.")
        api.handle("POST", "/tasks", headers=self.auth(), body=json.dumps({"task_id": "t1", "prompt": "Hi"}))

        self.assertEqual(api.handle("GET", "/state", headers={}).status, 401)
        self.assertEqual(api.handle("GET", "/facts", headers={}).status, 401)

        state = api.handle("GET", "/state", headers=self.auth())
        self.assertEqual(state.status, 200)
        self.assertEqual(len(state.body["tasks"]), 1)
        self.assertEqual(state.body["approvals"], [])
        self.assertEqual([p["id"] for p in state.body["proposals"]], [proposal["id"]])
        self.assertEqual(state.body["facts"], ["Creator uses Neovim."])
        self.assertEqual(
            state.body["messages"],
            [
                {"role": "user", "content": "Hi"},
                {"role": "assistant", "content": "Hello creator!"},
            ],
        )

        facts = api.handle("GET", "/facts", headers=self.auth())
        self.assertEqual(facts.status, 200)
        self.assertEqual(facts.body, {"facts": ["Creator uses Neovim."]})

    def test_multi_session_crud_and_state_isolation(self):
        api, managed = self.build_api(final("Alpha reply"), final("Beta reply"))
        managed.memory.add_fact("Shared realm fact.")

        created_a = api.handle(
            "POST",
            "/sessions",
            headers=self.auth(),
            body=json.dumps({"session_id": "alpha", "title": "Alpha Chat"}),
        )
        self.assertEqual(created_a.status, 200)
        created_b = api.handle(
            "POST",
            "/sessions",
            headers=self.auth(),
            body=json.dumps({"session_id": "beta"}),
        )
        self.assertEqual(created_b.status, 200)

        api.handle(
            "POST",
            "/tasks",
            headers=self.auth(),
            body=json.dumps({"task_id": "t-a", "prompt": "Hello alpha", "session_id": "alpha"}),
        )
        api.handle(
            "POST",
            "/tasks",
            headers=self.auth(),
            body=json.dumps({"task_id": "t-b", "prompt": "Hello beta", "session_id": "beta"}),
        )

        state_a = api.handle("GET", "/state?session_id=alpha", headers=self.auth())
        self.assertEqual(state_a.status, 200)
        self.assertEqual(state_a.body["active_session"], "alpha")
        self.assertEqual(
            [(m["role"], m["content"]) for m in state_a.body["messages"]],
            [("user", "Hello alpha"), ("assistant", "Alpha reply")],
        )
        self.assertEqual(len(state_a.body["sessions"]), 2)
        task_sessions = {t["task_id"]: t["session_id"] for t in state_a.body["tasks"]}
        self.assertEqual(task_sessions, {"t-a": "alpha", "t-b": "beta"})

        renamed = api.handle(
            "POST",
            "/sessions/beta/rename",
            headers=self.auth(),
            body=json.dumps({"title": "Beta Renamed"}),
        )
        self.assertEqual(renamed.status, 200)
        self.assertEqual(renamed.body["session"]["title"], "Beta Renamed")

        deleted = api.handle("POST", "/sessions/alpha/delete", headers=self.auth())
        self.assertEqual(deleted.status, 200)
        self.assertEqual(api.handle("GET", "/sessions/alpha", headers=self.auth()).status, 404)
        # Durable realm facts are untouched when a chat session is deleted.
        self.assertEqual(managed.memory.facts(), ["Shared realm fact."])

        bad_sid = api.handle(
            "POST",
            "/sessions",
            headers=self.auth(),
            body=json.dumps({"session_id": "../escape"}),
        )
        self.assertEqual(bad_sid.status, 400)

    def test_state_exposes_approval_session_id_and_expiry_status(self):
        api, managed = self.build_api(tool_call("web_search", query="blocked"), final("waiting"))
        api.handle(
            "POST",
            "/tasks",
            headers=self.auth(),
            body=json.dumps({"task_id": "t-exp", "prompt": "search", "session_id": "alpha"}),
        )
        approval = managed.approval_store.list(status=PENDING)[0]

        fresh_state = api.handle("GET", "/state?session_id=alpha", headers=self.auth())
        self.assertEqual(fresh_state.body["approvals"][0]["session_id"], "alpha")
        self.assertFalse(fresh_state.body["approvals"][0]["expired"])

        records = managed.approval_store._load()
        records[0]["expires_at"] = "2000-01-01T00:00:00+00:00"
        managed.approval_store._save(records)

        expired_state = api.handle("GET", "/state?session_id=alpha", headers=self.auth())
        self.assertTrue(expired_state.body["approvals"][0]["expired"])

        resumed = api.handle(
            "POST",
            f"/approvals/{approval.id}",
            headers=self.auth(),
            body=json.dumps({"task_id": "t-exp", "approved": True}),
        )
        self.assertEqual(resumed.status, 200)
        self.assertEqual(resumed.body["task"]["state"], "failed")
        self.assertIn("expired", resumed.body["task"]["message"])
        self.assertEqual(api.handle("GET", "/approvals", headers=self.auth()).body["approvals"], [])

    def test_skill_proposal_and_skills_routes_require_auth_and_manage_install_lifecycle(self):
        from core.skill_proposals import SkillProposalStore
        from core import skills as core_skills

        core_skills.reset_skills()
        try:
            realm_cfg = RealmConfig(
                name="personal",
                env_file=self.root / ".env.personal",
                data_dir=self.root / "data",
                skills_dir=self.root / "realm_skills",
            )
            api, managed = self.build_api(final("unused"), realm_config=realm_cfg)
            store = SkillProposalStore(managed.memory.dir / "skill_proposals.json", skills_dir=realm_cfg.skills_dir)
            proposal = store.propose("Code Reviewer", "Review PRs sharply.", "Focus on bugs first.")

            self.assertEqual(api.handle("GET", "/skills/proposals", headers={}).status, 401)
            self.assertEqual(api.handle("GET", "/skills", headers={}).status, 401)

            listed = api.handle("GET", "/skills/proposals", headers=self.auth())
            self.assertEqual(listed.status, 200)
            self.assertEqual([p["id"] for p in listed.body["proposals"]], [proposal["id"]])

            state_before = api.handle("GET", "/state", headers=self.auth())
            self.assertEqual(len(state_before.body["skill_proposals"]), 1)
            self.assertEqual(list((self.root / "realm_skills").glob("*.py")), [])

            approved = api.handle(
                "POST",
                f"/skills/proposals/{proposal['id']}",
                headers=self.auth(),
                body=json.dumps({"approved": True}),
            )
            self.assertEqual(approved.status, 200)
            self.assertEqual(approved.body["proposal"]["status"], "installed")
            self.assertTrue((self.root / "realm_skills" / "code_reviewer.py").is_file())

            # Duplicate approval fails cleanly with 409
            dup = api.handle(
                "POST",
                f"/skills/proposals/{proposal['id']}",
                headers=self.auth(),
                body=json.dumps({"approved": False}),
            )
            self.assertEqual(dup.status, 409)

            skills_resp = api.handle("GET", "/skills", headers=self.auth())
            self.assertEqual(skills_resp.status, 200)
            self.assertIn("Code Reviewer", [s["name"] for s in skills_resp.body["skills"]])

            uninstalled = api.handle(
                "POST",
                f"/skills/proposals/{proposal['id']}",
                headers=self.auth(),
                body=json.dumps({"action": "uninstall"}),
            )
            self.assertEqual(uninstalled.status, 200)
            self.assertEqual(uninstalled.body["proposal"]["status"], "uninstalled")
            self.assertFalse((self.root / "realm_skills" / "code_reviewer.py").exists())
        finally:
            core_skills.reset_skills()

    def test_reminder_routes_require_auth_and_support_crud_and_run_due(self):
        api, _ = self.build_api(final("unused"))
        self.assertEqual(api.handle("GET", "/reminders", headers={}).status, 401)
        self.assertEqual(api.handle("POST", "/reminders", headers={}, body=json.dumps({"title": "x", "due_at": "+1h"})).status, 401)

        created_due = api.handle(
            "POST",
            "/reminders",
            headers=self.auth(),
            body=json.dumps({"title": "Pay bills", "due_at": "2020-01-01T00:00:00Z", "message": "Electric"}),
        )
        self.assertEqual(created_due.status, 200)
        rid_due = created_due.body["reminder"]["id"]
        self.assertTrue(created_due.body["reminder"]["due"])

        created_future = api.handle(
            "POST",
            "/reminders",
            headers=self.auth(),
            body=json.dumps({"title": "Annual checkup", "due_at": "2099-01-01T00:00:00Z"}),
        )
        self.assertEqual(created_future.status, 200)
        rid_future = created_future.body["reminder"]["id"]

        state = api.handle("GET", "/state", headers=self.auth())
        self.assertEqual(len(state.body["reminders"]), 2)

        run_due = api.handle("POST", "/reminders/run-due", headers=self.auth(), body="{}")
        self.assertEqual(run_due.status, 200)
        self.assertEqual(run_due.body["triggered_count"], 1)
        self.assertEqual(run_due.body["triggered"][0]["id"], rid_due)

        # Triggered one-time reminder remains visible in active state until completed or dismissed.
        state_after_run = api.handle("GET", "/state", headers=self.auth())
        after_map = {r["id"]: r["status"] for r in state_after_run.body["reminders"]}
        self.assertEqual(after_map.get(rid_due), "triggered")
        self.assertEqual(after_map.get(rid_future), "pending")

        completed = api.handle("POST", f"/reminders/{rid_due}/complete", headers=self.auth(), body="{}")
        self.assertEqual(completed.status, 200)
        self.assertEqual(completed.body["reminder"]["status"], "completed")

        dismissed = api.handle("POST", f"/reminders/{rid_future}/dismiss", headers=self.auth(), body="{}")
        self.assertEqual(dismissed.status, 200)
        self.assertEqual(dismissed.body["reminder"]["status"], "dismissed")

        bad = api.handle(
            "POST",
            "/reminders",
            headers=self.auth(),
            body=json.dumps({"title": "", "due_at": "+10m"}),
        )
        self.assertEqual(bad.status, 400)

    def test_public_info_and_pairing_and_devices_routes(self):
        from celestia.tokens import FilePairingCodeStore, FileTokenStore, PAIRING_CODE_PREFIX, TOKEN_PREFIX

        managed = build_managed_worker(
            memory_dir=self.root / "memory",
            ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json",
            llm=FakeLLM([final("unused")]),
        )
        token_store = FileTokenStore(self.root / "tokens.json")
        pairing_store = FilePairingCodeStore(self.root / "pairing_codes.json")
        realm_cfg = RealmConfig(
            name="personal",
            realm_id="realm-personal-01",
            label="Personal",
            color="#1f5fbf",
            notice="Home realm",
        )
        api = LocalPaimonApi(
            managed.worker,
            token="secret",
            realm_config=realm_cfg,
            token_store=token_store,
            pairing_store=pairing_store,
        )

        # GET /info is unauthenticated and returns realm_id + pairing_modes
        info = api.handle("GET", "/info", headers={})
        self.assertEqual(info.status, 200)
        self.assertEqual(info.body["realm_id"], "realm-personal-01")
        self.assertEqual(info.body["realm"], "personal")
        self.assertEqual(info.body["label"], "Personal")
        self.assertEqual(info.body["pairing_modes"], ["bootstrap", "code"])

        # POST /pair rejects bad credentials cleanly
        bad_pair = api.handle(
            "POST",
            "/pair",
            headers={},
            body=json.dumps({"bootstrap_token": "wrong", "label": "Phone"}),
        )
        self.assertEqual(bad_pair.status, 401)

        # POST /pair with bootstrap_token issues a device token
        boot_pair = api.handle(
            "POST",
            "/pair",
            headers={},
            body=json.dumps({"bootstrap_token": "secret", "label": "Browser A", "expiry_days": 30}),
        )
        self.assertEqual(boot_pair.status, 200)
        self.assertTrue(boot_pair.body["ok"])
        self.assertTrue(boot_pair.body["token"].startswith(TOKEN_PREFIX))
        self.assertEqual(boot_pair.body["realm_id"], "realm-personal-01")
        tok_a = boot_pair.body["token"]
        dev_a_id = boot_pair.body["device"]["id"]

        # POST /pair-codes creates a single-use code; POST /pair consumes it once
        code_resp = api.handle(
            "POST",
            "/pair-codes",
            headers={"Authorization": f"Bearer {tok_a}"},
            body=json.dumps({"label": "Phone B", "ttl_seconds": 300, "expiry_days": 14}),
        )
        self.assertEqual(code_resp.status, 200)
        code = code_resp.body["code"]
        self.assertTrue(code.startswith(PAIRING_CODE_PREFIX))

        code_pair = api.handle(
            "POST",
            "/pair",
            headers={},
            body=json.dumps({"code": code, "label": "Pixel 9"}),
        )
        self.assertEqual(code_pair.status, 200)
        self.assertEqual(code_pair.body["device"]["label"], "Pixel 9")
        tok_b = code_pair.body["token"]
        dev_b_id = code_pair.body["device"]["id"]

        # Replaying the consumed one-time code fails closed
        replay = api.handle(
            "POST",
            "/pair",
            headers={},
            body=json.dumps({"code": code, "label": "Attacker"}),
        )
        self.assertEqual(replay.status, 401)

        # GET /devices lists both devices and DELETE /devices/:id revokes one
        devices = api.handle("GET", "/devices", headers={"Authorization": f"Bearer {tok_b}"})
        self.assertEqual(devices.status, 200)
        self.assertEqual(devices.body["current_token_id"], dev_b_id)
        self.assertEqual(len(devices.body["devices"]), 2)

        deleted = api.handle(
            "DELETE",
            f"/devices/{dev_a_id}",
            headers={"Authorization": f"Bearer {tok_b}"},
        )
        self.assertEqual(deleted.status, 200)
        self.assertTrue(deleted.body["device"]["revoked"])
        self.assertEqual(api.handle("GET", "/realm", headers={"Authorization": f"Bearer {tok_a}"}).status, 401)
        self.assertEqual(api.handle("GET", "/realm", headers={"Authorization": f"Bearer {tok_b}"}).status, 200)


if __name__ == "__main__":
    unittest.main()
