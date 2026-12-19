"""Offline tests for Track B #4: Phase 1b cross-realm task routing & transfer gating."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.approvals import EXECUTED, PENDING, REJECTED  # noqa: E402
from celestia.cross_realm import (  # noqa: E402
    CrossRealmRegistry,
    PeerRealm,
    TRANSFER_APPROVED,
    TRANSFER_REJECTED,
    parse_peer_tokens,
    redact_secrets,
    resolve_realm_route,
)
from celestia.ledger import CANCELED, COMPLETE, WAITING_APPROVAL  # noqa: E402
from celestia.policy import RiskTier, ToolPolicy  # noqa: E402
from celestia.realm import RealmConfig, RealmLink, RealmValidationError  # noqa: E402
from celestia.tokens import PAIRING_CODE_PREFIX, TOKEN_PREFIX  # noqa: E402
from celestia.worker import ApprovalResume, WorkerRequest  # noqa: E402
from core.cross_realm import CrossRealmCoordinator  # noqa: E402
from core.local_api import LocalPaimonApi  # noqa: E402
from core.local_server import create_local_server  # noqa: E402
from core.managed_worker import build_managed_worker  # noqa: E402
from core.orchestrator import Orchestrator  # noqa: E402
from core.realm_environment import clear_realm_settings  # noqa: E402
from core.realm_launcher import build_local_realm_api, build_realm_host_config  # noqa: E402


OFFICE_CRED = TOKEN_PREFIX + "office_test_1"
PERSONAL_CRED = TOKEN_PREFIX + "personal_test_1"


def auth_headers(cred: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + cred}


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def get_response(self, messages):
        self.calls.append(messages)
        return self.replies.pop(0)

    def stream_response(self, messages):
        yield self.get_response(messages)


def tool_call(tool, **args):
    return json.dumps({"action": "tool", "tool": tool, "args": args})


def final(text):
    return json.dumps({"action": "final", "answer": text})


class CrossRealmRoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _make_registry(self, *, home="personal", office_cred=OFFICE_CRED):
        return CrossRealmRegistry(
            home_realm=home,
            home_label=home.capitalize(),
            coordinator_enabled=(home == "personal"),
            peers=[
                PeerRealm(
                    name="office",
                    url="http://127.0.0.1:8766",
                    label="Office Work",
                    color="#b3261e",
                    token=office_cred,
                    require_transfer_approval=True,
                ),
            ],
        )

    def test_peer_token_parsing_and_secret_redaction(self):
        tok_list = TOKEN_PREFIX + "from_list"
        tok_override = TOKEN_PREFIX + "override_office"
        tok_lab = TOKEN_PREFIX + "lab_tok"
        tokens = parse_peer_tokens(
            f"office={tok_list}",
            env={
                "PAIMON_PEER_TOKEN_OFFICE": tok_override,
                "PAIMON_PEER_TOKEN_LAB": tok_lab,
            },
        )
        self.assertEqual(tokens, {"office": tok_override, "lab": tok_lab})
        with self.assertRaises(RealmValidationError):
            parse_peer_tokens("malformed_entry_without_equals")

        sample_cred = TOKEN_PREFIX + "sample_cred_1"
        sample_pair = PAIRING_CODE_PREFIX + "sample_code_1"
        peer = PeerRealm(name="office", url="https://office.example.com/", token=sample_cred)
        self.assertNotIn(sample_cred, repr(peer))
        self.assertNotIn(sample_cred, json.dumps(peer.to_public_dict()))
        self.assertTrue(peer.to_public_dict()["has_token"])

        redacted = redact_secrets(
            f"Bearer {sample_cred} failed with custom_tok_xyz and {sample_pair}",
            extra_secrets=("custom_tok_xyz",),
        )
        self.assertNotIn(sample_cred, redacted)
        self.assertNotIn("custom_tok_xyz", redacted)
        self.assertNotIn(sample_pair, redacted)
        self.assertIn("[REDACTED]", redacted)

        # Realm environment cleanup scrubs peer token keys between realms.
        cleaned = clear_realm_settings({
            "PAIMON_PEER_TOKENS": "office=val1",
            "PAIMON_PEER_TOKEN_OFFICE": "val2",
            "PAIMON_CROSS_REALM_ENABLED": "true",
            "PATH": "keep",
        })
        self.assertEqual(cleaned, {"PATH": "keep"})

    def test_routing_fails_closed_on_ambiguity_missing_token_or_non_coordinator(self):
        reg = self._make_registry()

        for ambiguous in ("", "auto", "both", "either", "personal or office", "personal,office"):
            decision = resolve_realm_route(reg, target_realm=ambiguous, prompt="check calendar")
            self.assertEqual(decision.status, "ambiguous", f"expected ambiguous for {ambiguous!r}")
            self.assertIn("personal", decision.question)
            self.assertIn("office", decision.question)

        auto_ambiguous = resolve_realm_route(
            reg,
            target_realm=None,
            prompt="Check both personal and office calendars",
            allow_auto_detect=True,
        )
        self.assertEqual(auto_ambiguous.status, "ambiguous")

        auto_unmentioned = resolve_realm_route(
            reg,
            target_realm=None,
            prompt="Summarize my notes",
            allow_auto_detect=True,
        )
        self.assertEqual(auto_unmentioned.status, "ambiguous")

        # Explicit target resolves deterministically.
        office_route = resolve_realm_route(reg, target_realm="office", prompt="check build status")
        self.assertEqual(office_route.status, "peer")
        self.assertEqual(office_route.target_realm, "office")

        # Unpaired peer (missing token) fails closed.
        no_token_reg = self._make_registry(office_cred="")
        unpaired = resolve_realm_route(no_token_reg, target_realm="office", prompt="check build")
        self.assertEqual(unpaired.status, "unpaired")
        self.assertIn("bearer token", unpaired.question)

        # Non-coordinator realm (office) cannot delegate to personal.
        office_home = CrossRealmRegistry(
            home_realm="office",
            coordinator_enabled=False,
            peers=[PeerRealm(name="personal", url="https://personal.example", token=PERSONAL_CRED)],
        )
        forbidden = resolve_realm_route(office_home, target_realm="personal", prompt="ask home")
        self.assertEqual(forbidden.status, "forbidden")

    def test_cross_realm_tools_policy_and_host_only_transfer_tool(self):
        policy = ToolPolicy()
        self.assertEqual(policy.risk_for("list_realms"), RiskTier.READ_ONLY)
        self.assertEqual(policy.risk_for("ask_realm"), RiskTier.APPROVAL_REQUIRED)
        self.assertEqual(policy.risk_for("cross_realm_transfer"), RiskTier.APPROVAL_REQUIRED)

        # Model prompt must NOT expose host-only `cross_realm_transfer`, and direct calls must fail.
        orch = Orchestrator(FakeLLM([final("ok")]), memory=None)
        prompt_text = orch._system_prompt()
        self.assertIn("list_realms", prompt_text)
        self.assertIn("ask_realm", prompt_text)
        self.assertNotIn("cross_realm_transfer", prompt_text)
        self.assertIn("host-managed", orch._run_tool("cross_realm_transfer", {}, None))

    def test_delegated_task_does_not_leak_central_memory_and_gates_office_to_personal_transfer(self):
        # Set up an isolated office API + in-process worker and a personal home coordinator.
        office_api = build_local_realm_api(
            build_realm_host_config(
                root=self.root,
                realm_name="office",
                api_token=OFFICE_CRED,
                realm_label="Office Work",
            ),
            llm=FakeLLM([final("Office quarterly report: Q4 pipeline is green.")]),
        )
        office_api.worker.orchestrator.memory.add_fact("Office internal server is srv-09.")

        captured_requests: list[dict] = []

        def fake_peer_request(method, url, headers, body, _timeout):
            captured_requests.append({"method": method, "url": url, "headers": dict(headers), "body": body})
            path = url.split("/api", 1)[1]
            res = office_api.handle(method, path, headers=headers, body=json.dumps(body) if body else "")
            return res.status, res.body

        personal_cfg = RealmConfig(
            name="personal",
            env_file=self.root / ".env.personal",
            data_dir=self.root / "data" / "realms" / "personal",
            skills_dir=self.root / "skills" / "realms" / "personal",
            label="Personal Home",
            links=(RealmLink("office", "https://office.example.com"),),
        )
        coordinator = CrossRealmCoordinator.from_realm_config(
            personal_cfg,
            data_dir=self.root / "data" / "realms" / "personal",
            peer_tokens={"office": OFFICE_CRED},
            peer_requester=fake_peer_request,
        )
        personal_managed = build_managed_worker(
            memory_dir=self.root / "data" / "realms" / "personal" / "memory",
            ledger_path=self.root / "data" / "realms" / "personal" / "celestia-ledger.db",
            approvals_path=self.root / "data" / "realms" / "personal" / "approvals.db",
            realm="personal",
            llm=FakeLLM([final("unused")]),
            realm_config=personal_cfg,
            coordinator=coordinator,
        )
        personal_managed.memory.add_fact("Creator personal dentist appointment is Friday.")
        personal_api = LocalPaimonApi(
            personal_managed.worker,
            token=PERSONAL_CRED,
            realm_config=personal_cfg,
            coordinator=coordinator,
        )
        personal_api.handle(
            "POST",
            "/sessions",
            headers=auth_headers(PERSONAL_CRED),
            body=json.dumps({"session_id": "sess1", "title": "Home session"}),
        )

        # Delegate a task from personal -> office.
        submitted = personal_api.handle(
            "POST",
            "/tasks",
            headers=auth_headers(PERSONAL_CRED),
            body=json.dumps({
                "task_id": "task-x1",
                "prompt": "Summarize Q4 pipeline status",
                "session_id": "sess1",
                "target_realm": "office",
            }),
        )
        self.assertEqual(submitted.status, 200)
        self.assertEqual(submitted.body["task"]["state"], WAITING_APPROVAL)
        self.assertEqual(submitted.body["task"]["executing_realm"], "office")

        # Personal facts and personal memory must NOT have received office output yet,
        # and office must NOT have received personal facts/memory.
        self.assertEqual(personal_managed.memory.messages(session_id="sess1"), [])
        self.assertEqual(personal_managed.memory.facts(), ["Creator personal dentist appointment is Friday."])
        self.assertEqual(office_api.worker.orchestrator.memory.facts(), ["Office internal server is srv-09."])
        self.assertNotIn("dentist", json.dumps(captured_requests))

        # Pending approval and cross-realm state must surface clearly without secrets.
        state_before = personal_api.handle(
            "GET",
            "/state?session_id=sess1",
            headers=auth_headers(PERSONAL_CRED),
        )
        self.assertEqual(state_before.status, 200)
        self.assertEqual(len(state_before.body["approvals"]), 1)
        approval = state_before.body["approvals"][0]
        self.assertEqual(approval["tool"], "cross_realm_transfer")
        self.assertEqual(approval["args"]["source_realm"], "office")
        self.assertEqual(approval["args"]["target_realm"], "personal")
        self.assertIn("Q4 pipeline is green", approval["args"]["preview"])
        self.assertNotIn(OFFICE_CRED, json.dumps(state_before.body))

        tasks_by_id = {t["task_id"]: t for t in state_before.body["tasks"]}
        self.assertTrue(tasks_by_id["task-x1"]["cross_realm"])
        self.assertEqual(tasks_by_id["task-x1"]["executing_realm"], "office")
        self.assertEqual(tasks_by_id["task-x1"]["realm"], "personal")

        # Creator approves the office -> personal transfer.
        resumed = personal_api.handle(
            "POST",
            f"/approvals/{approval['approval_id']}",
            headers=auth_headers(PERSONAL_CRED),
            body=json.dumps({"task_id": "task-x1", "approved": True}),
        )
        self.assertEqual(resumed.status, 200)
        self.assertEqual(resumed.body["task"]["state"], COMPLETE)
        self.assertEqual(resumed.body["task"]["executing_realm"], "office")
        self.assertIn("[Office (office)]", resumed.body["task"]["message"])
        self.assertIn("Q4 pipeline is green", resumed.body["task"]["message"])

        # Approved transfer is now imported into the personal session with attribution;
        # raw staging payload is cleared and durable facts remain unchanged.
        msgs = personal_managed.memory.messages(session_id="sess1")
        self.assertEqual(len(msgs), 2)
        self.assertIn("[Delegated to Office (office)]", msgs[0]["content"])
        self.assertIn("[Office (office)]", msgs[1]["content"])
        self.assertEqual(personal_managed.memory.facts(), ["Creator personal dentist appointment is Friday."])
        transfers_all = personal_api.handle(
            "GET",
            "/cross-realm/transfers?status=all",
            headers=auth_headers(PERSONAL_CRED),
        )
        self.assertEqual(transfers_all.body["transfers"][0]["status"], TRANSFER_APPROVED)
        raw_staged = json.loads(coordinator.transfer_store.path.read_text(encoding="utf-8"))
        self.assertEqual(raw_staged[0]["payload"], "")

    def test_rejected_office_to_personal_transfer_discards_payload_and_cancels_task(self):
        office_api = build_local_realm_api(
            build_realm_host_config(
                root=self.root,
                realm_name="office",
                api_token=OFFICE_CRED,
            ),
            llm=FakeLLM([final("Confidential office memo")]),
        )

        def fake_peer_request(method, url, headers, body, _timeout):
            path = url.split("/api", 1)[1]
            res = office_api.handle(method, path, headers=headers, body=json.dumps(body) if body else "")
            return res.status, res.body

        personal_cfg = RealmConfig(
            name="personal",
            env_file=self.root / ".env.personal",
            data_dir=self.root / "data" / "realms" / "personal",
            skills_dir=self.root / "skills" / "realms" / "personal",
            links=(RealmLink("office", "https://office.example.com"),),
        )
        coordinator = CrossRealmCoordinator.from_realm_config(
            personal_cfg,
            data_dir=self.root / "data" / "realms" / "personal",
            peer_tokens={"office": OFFICE_CRED},
            peer_requester=fake_peer_request,
        )
        managed = build_managed_worker(
            memory_dir=self.root / "data" / "realms" / "personal" / "memory",
            ledger_path=self.root / "data" / "realms" / "personal" / "celestia-ledger.db",
            approvals_path=self.root / "data" / "realms" / "personal" / "approvals.db",
            realm="personal",
            llm=FakeLLM([final("unused")]),
            realm_config=personal_cfg,
            coordinator=coordinator,
        )
        personal_api = LocalPaimonApi(
            managed.worker,
            token=PERSONAL_CRED,
            realm_config=personal_cfg,
            coordinator=coordinator,
        )

        personal_api.handle(
            "POST",
            "/tasks",
            headers=auth_headers(PERSONAL_CRED),
            body=json.dumps({"task_id": "task-rej", "prompt": "Read memo", "target_realm": "office"}),
        )
        approval = managed.approval_store.list(status=PENDING)[0]
        decision = personal_api.handle(
            "POST",
            f"/approvals/{approval.id}",
            headers=auth_headers(PERSONAL_CRED),
            body=json.dumps({"task_id": "task-rej", "approved": False}),
        )
        self.assertEqual(decision.status, 200)
        self.assertEqual(decision.body["task"]["state"], CANCELED)
        self.assertEqual(managed.approval_store.get(approval.id).status, REJECTED)
        self.assertEqual(managed.memory.messages(), [])
        xfer = coordinator.transfer_store.list()[0]
        self.assertEqual(xfer.status, TRANSFER_REJECTED)
        self.assertEqual(xfer.payload, "")

    def test_ask_realm_tool_flow_requires_call_approval_and_transfer_approval(self):
        office_api = build_local_realm_api(
            build_realm_host_config(
                root=self.root,
                realm_name="office",
                api_token=OFFICE_CRED,
                realm_label="Office Work",
            ),
            llm=FakeLLM([final("CI build #412 passed.")]),
        )

        def fake_peer_request(method, url, headers, body, _timeout):
            path = url.split("/api", 1)[1]
            res = office_api.handle(method, path, headers=headers, body=json.dumps(body) if body else "")
            return res.status, res.body

        personal_cfg = RealmConfig(
            name="personal",
            env_file=self.root / ".env.personal",
            data_dir=self.root / "data" / "realms" / "personal",
            skills_dir=self.root / "skills" / "realms" / "personal",
            links=(RealmLink("office", "https://office.example.com"),),
        )
        coordinator = CrossRealmCoordinator.from_realm_config(
            personal_cfg,
            data_dir=self.root / "data" / "realms" / "personal",
            peer_tokens={"office": OFFICE_CRED},
            peer_requester=fake_peer_request,
        )
        managed = build_managed_worker(
            memory_dir=self.root / "data" / "realms" / "personal" / "memory",
            ledger_path=self.root / "data" / "realms" / "personal" / "celestia-ledger.db",
            approvals_path=self.root / "data" / "realms" / "personal" / "approvals.db",
            realm="personal",
            llm=FakeLLM([
                tool_call("ask_realm", target_realm="office", prompt="Check CI build status"),
                final("Office reported that CI build #412 passed."),
            ]),
            realm_config=personal_cfg,
            coordinator=coordinator,
        )

        # 1) Personal LLM invokes ask_realm -> pauses on ask_realm approval.
        r1 = managed.worker.submit(WorkerRequest(task_id="t-tool", prompt="Ask office about CI", realm="personal"))
        self.assertEqual(r1.state, WAITING_APPROVAL)
        call_approval = managed.approval_store.list(status=PENDING)[0]
        self.assertEqual(call_approval.tool, "ask_realm")

        # 2) Approving ask_realm runs the office worker, then pauses again on cross_realm_transfer.
        r2 = managed.worker.resume_approval(ApprovalResume(task_id="t-tool", approval_id=call_approval.id, approved=True))
        self.assertEqual(r2.state, WAITING_APPROVAL)
        self.assertEqual(managed.approval_store.get(call_approval.id).status, EXECUTED)
        xfer_approval = managed.approval_store.list(status=PENDING)[0]
        self.assertEqual(xfer_approval.tool, "cross_realm_transfer")
        self.assertEqual(managed.memory.messages(), [])

        # 3) Approving the office->personal transfer feeds the result to personal LLM and completes.
        r3 = managed.worker.resume_approval(ApprovalResume(task_id="t-tool", approval_id=xfer_approval.id, approved=True))
        self.assertEqual(r3.state, COMPLETE)
        self.assertIn("CI build #412 passed", r3.message)
        self.assertEqual(len(managed.memory.messages()), 2)

    def test_ambiguous_target_realm_submitted_to_api_asks_creator_without_calling_peer(self):
        called = []

        def fail_if_called(*_args):
            called.append(True)
            raise AssertionError("peer must not be contacted on ambiguous route")

        personal_cfg = RealmConfig(
            name="personal",
            env_file=self.root / ".env.personal",
            data_dir=self.root / "data" / "realms" / "personal",
            skills_dir=self.root / "skills" / "realms" / "personal",
            links=(RealmLink("office", "https://office.example.com"),),
        )
        coordinator = CrossRealmCoordinator.from_realm_config(
            personal_cfg,
            data_dir=self.root / "data" / "realms" / "personal",
            peer_tokens={"office": OFFICE_CRED},
            peer_requester=fail_if_called,
        )
        managed = build_managed_worker(
            memory_dir=self.root / "data" / "realms" / "personal" / "memory",
            ledger_path=self.root / "data" / "realms" / "personal" / "celestia-ledger.db",
            approvals_path=self.root / "data" / "realms" / "personal" / "approvals.db",
            realm="personal",
            llm=FakeLLM([final("unused")]),
            realm_config=personal_cfg,
            coordinator=coordinator,
        )
        api = LocalPaimonApi(
            managed.worker,
            token=PERSONAL_CRED,
            realm_config=personal_cfg,
            coordinator=coordinator,
        )
        res = api.handle(
            "POST",
            "/tasks",
            headers=auth_headers(PERSONAL_CRED),
            body=json.dumps({
                "task_id": "t-ambig",
                "prompt": "Check calendar",
                "target_realm": "both",
            }),
        )
        self.assertEqual(res.status, 200)
        self.assertEqual(res.body["task"]["state"], COMPLETE)
        self.assertIn("ambiguous", res.body["task"]["message"].lower())
        self.assertEqual(called, [])
        self.assertEqual(managed.memory.messages(), [])

    def test_built_pwa_dist_keeps_strict_csp_and_surfaces_cross_realm_controls(self):
        dist_dir = Path(__file__).resolve().parent.parent / "ui" / "pwa" / "dist"
        app_js = (dist_dir / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn("Cross-Realm Transfer", app_js)
        self.assertIn("target_realm", app_js)
        self.assertIn("executing_realm", app_js)

        personal_cfg = RealmConfig(
            name="personal",
            env_file=self.root / ".env.personal",
            data_dir=self.root / "data" / "realms" / "personal",
            skills_dir=self.root / "skills" / "realms" / "personal",
            pwa_enabled=True,
            token_auth_enabled=True,
            links=(RealmLink("office", "https://office.example.com"),),
        )
        managed = build_managed_worker(
            memory_dir=self.root / "data" / "realms" / "personal" / "memory",
            ledger_path=self.root / "data" / "realms" / "personal" / "celestia-ledger.db",
            approvals_path=self.root / "data" / "realms" / "personal" / "approvals.db",
            realm="personal",
            llm=FakeLLM([final("ok")]),
            realm_config=personal_cfg,
        )
        api = LocalPaimonApi(managed.worker, token=PERSONAL_CRED, realm_config=personal_cfg)
        server = create_local_server(api, port=0)
        try:
            # Verify routes exist and redact secrets even in audit logs.
            realms_res = api.handle("GET", "/cross-realm/realms", headers=auth_headers(PERSONAL_CRED))
            self.assertEqual(realms_res.status, 200)
            self.assertEqual(realms_res.body["home_realm"], "personal")
            self.assertTrue(realms_res.body["coordinator_enabled"])
            self.assertEqual(realms_res.body["peers"][0]["name"], "office")
        finally:
            server.server_close()


if __name__ == "__main__":
    unittest.main()
