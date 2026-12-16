"""Orchestrator tests (merged from the Claude + Antigravity lineages)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.approvals import APPROVED, EXECUTED, PENDING, REJECTED, FileApprovalStore  # noqa: E402
from celestia.ledger import WAITING_APPROVAL, FileLedger  # noqa: E402
from celestia.policy import RiskTier  # noqa: E402
from core.memory import Memory  # noqa: E402
from core.orchestrator import Orchestrator, extract_json  # noqa: E402
from tools import REGISTRY  # noqa: E402


class FakeLLM:
    """Scripted stand-in for LLMManager."""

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


def orch_risk():
    return RiskTier.APPROVAL_REQUIRED


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.memory = Memory(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, *replies):
        fake = FakeLLM(replies)
        return Orchestrator(fake, self.memory), fake

    def make_managed(self, *replies):
        fake = FakeLLM(replies)
        store = FileApprovalStore(Path(self.tmp.name) / "approvals.json")
        return Orchestrator(fake, self.memory, approval_store=store), fake, store

    def make_managed_with_ledger(self, *replies):
        fake = FakeLLM(replies)
        ledger = FileLedger(Path(self.tmp.name) / "ledger.json")
        store = FileApprovalStore(Path(self.tmp.name) / "approvals.json", ledger=ledger)
        return Orchestrator(fake, self.memory, approval_store=store, ledger=ledger), fake, store, ledger

    def test_direct_answer(self):
        orch, _ = self.make(final("Hello."))
        self.assertEqual(orch.respond("hi"), "Hello.")

    def test_tool_then_final(self):
        orch, fake = self.make(tool_call("current_time"), final("It is time."))
        seen = []
        out = orch.respond("what time is it", on_tool=lambda n, a, r: seen.append(n))
        self.assertEqual(out, "It is time.")
        self.assertEqual(seen, ["current_time"])
        self.assertIn("TOOL_RESULT [current_time]", fake.calls[1][-1]["content"])

    def test_status_callbacks_show_tool_progress_and_summary_phase(self):
        orch, _ = self.make(tool_call("current_time"), final("It is time."))
        statuses = []

        self.assertEqual(orch.respond("time", status_callback=statuses.append), "It is time.")

        self.assertIn("thinking...", statuses)
        self.assertIn("checking the clock...", statuses)
        self.assertIn("current_time finished; summarizing result...", statuses)

    def test_managed_turn_records_progress_stages_in_task_ledger(self):
        orch, _, _, ledger = self.make_managed_with_ledger(tool_call("current_time"), final("It is time."))
        task = ledger.create_task("time")

        orch.execute_turn([{"role": "user", "content": "time"}], task_id=task.id)

        progress = [event.payload for event in ledger.list_events(task.id) if event.type == "worker.progress"]
        self.assertEqual([item["stage"] for item in progress], ["thinking", "tool", "summarizing", "thinking"])
        self.assertEqual(progress[1]["tool"], "current_time")

    def test_daily_briefing_has_specific_status_text(self):
        orch, _ = self.make(final("ok"))

        self.assertEqual(orch._format_tool_status("daily_briefing", {}), "building your daily briefing...")

    def test_plain_text_is_accepted(self):
        orch, _ = self.make("Just a plain reply.")
        self.assertEqual(orch.respond("hi"), "Just a plain reply.")

    def test_json_inside_code_fence(self):
        orch, _ = self.make("```json\n" + final("fenced") + "\n```")
        self.assertEqual(orch.respond("hi"), "fenced")

    def test_malformed_json_retries_once(self):
        orch, _ = self.make('{"action": "final", "answer": "oops', final("recovered"))
        self.assertEqual(orch.respond("hi"), "recovered")

    def test_unknown_tool_is_reported_not_crashed(self):
        orch, fake = self.make(tool_call("launch_missiles"), final("I can't do that."))
        self.assertEqual(orch.respond("do it"), "I can't do that.")
        self.assertIn("Unknown tool", fake.calls[1][-1]["content"])

    def test_open_app_respects_allowlist(self):
        orch, fake = self.make(tool_call("open_app", name="regedit"), final("Refused."))
        orch.respond("open regedit")
        self.assertIn("not allowed", fake.calls[1][-1]["content"])

    def test_antigravity_tool_shape_accepted(self):
        # Antigravity style: {"tool": ..., "parameters": {...}} with no "action".
        orch, fake = self.make(json.dumps({"tool": "current_time", "parameters": {}}), final("done"))
        self.assertEqual(orch.respond("time"), "done")
        self.assertIn("TOOL_RESULT [current_time]", fake.calls[1][-1]["content"])

    def test_codex_tool_shape_accepted(self):
        orch, fake = self.make(json.dumps({"tool": "current_time", "args": {}}), final("done"))
        self.assertEqual(orch.respond("time"), "done")

    def test_bad_args_reported(self):
        orch, fake = self.make(tool_call("current_time", bogus=1), final("ok"))
        orch.respond("time")
        self.assertIn("Bad arguments", fake.calls[1][-1]["content"])

    def test_allowed_tools_filter_prompt(self):
        orch, _ = self.make(final("ok"))
        prompt = orch._system_prompt(allowed_tools={"current_time"})
        self.assertIn("current_time", prompt)
        self.assertNotIn("web_search", prompt)

    def test_allowed_tools_blocks_dispatch(self):
        orch, fake = self.make(tool_call("web_search", query="blocked"), final("No search."))
        self.assertEqual(orch.respond("search", allowed_tools={"current_time"}), "No search.")
        self.assertIn("not allowed in this run", fake.calls[1][-1]["content"])

    def test_approval_required_tool_waits_and_does_not_execute(self):
        orch, fake, store = self.make_managed(tool_call("web_search", query="blocked"), final("Waiting."))
        self.assertEqual(orch.respond("search"), "Waiting.")
        pending = store.list(status=PENDING)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].tool, "web_search")
        self.assertEqual(pending[0].args, {"query": "blocked"})
        self.assertIn("WAITING_APPROVAL", fake.calls[1][-1]["content"])
        self.assertIn("The tool was not executed", fake.calls[1][-1]["content"])

    def test_approval_request_can_attach_to_task(self):
        orch, _, store, ledger = self.make_managed_with_ledger(tool_call("web_search", query="blocked"), final("Waiting."))
        task = ledger.create_task("Search", realm="personal")

        self.assertEqual(orch.respond("search", task_id=task.id), "Waiting.")
        pending = store.list(status=PENDING)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].task_id, task.id)
        self.assertEqual(ledger.get_task(task.id).state, WAITING_APPROVAL)

        events = ledger.list_events(task.id)
        self.assertIn("approval.requested", [event.type for event in events])
        self.assertIn("task.state_changed", [event.type for event in events])

    def test_approval_decisions_record_task_events(self):
        _, _, store, ledger = self.make_managed_with_ledger()
        task = ledger.create_task("Approval lifecycle")
        request = store.create_pending("web_search", {"query": "yes"}, orch_risk(), "yes", task_id=task.id)

        ok, msg = store.approve(request.id)
        self.assertTrue(ok, msg)
        self.assertIn("approval.approved", [event.type for event in ledger.list_events(task.id)])

    def test_approval_execution_records_task_event(self):
        orch, _, store, ledger = self.make_managed_with_ledger()
        task = ledger.create_task("Execute approval")
        request = store.create_pending("current_time", {}, orch_risk(), "approved", task_id=task.id)
        ok, msg = store.approve(request.id)
        self.assertTrue(ok, msg)

        orch.execute_approved_tool(request.id)

        self.assertIn("approval.executed", [event.type for event in ledger.list_events(task.id)])
        self.assertEqual(store.get(request.id).status, EXECUTED)

    def test_approval_reject_records_task_event(self):
        _, _, store, ledger = self.make_managed_with_ledger()
        task = ledger.create_task("Reject approval")
        request = store.create_pending("web_search", {"query": "no"}, orch_risk(), "no", task_id=task.id)

        ok, msg = store.reject(request.id)
        self.assertTrue(ok, msg)

        self.assertIn("approval.rejected", [event.type for event in ledger.list_events(task.id)])

    def test_duplicate_pending_approval_is_reused(self):
        orch, _, store = self.make_managed(tool_call("web_search", query="same"), tool_call("web_search", query="same"))
        first = orch._run_tool("web_search", {"query": "same"}, confirm=None)
        second = orch._run_tool("web_search", {"query": "same"}, confirm=None)
        self.assertIn("WAITING_APPROVAL", first)
        self.assertEqual(first, second)
        self.assertEqual(len(store.list(status=PENDING)), 1)

    def test_approval_expiry_is_persisted_and_enforced(self):
        _, _, store = self.make_managed()
        request = store.create_pending("current_time", {}, orch_risk(), expiry_seconds=-1)

        self.assertTrue(request.expires_at)
        ok, message = store.approve(request.id)

        self.assertFalse(ok)
        self.assertIn("expired", message)
        self.assertEqual(store.get(request.id).status, PENDING)
        ok, _, message = store.consume_approved(request.id, "current_time", {})
        self.assertFalse(ok)
        self.assertIn("not approved", message)

    def test_approved_expiry_blocks_consumption(self):
        _, _, store = self.make_managed()
        request = store.create_pending("current_time", {}, orch_risk(), expiry_seconds=60)
        ok, msg = store.approve(request.id)
        self.assertTrue(ok, msg)
        proposals_path = Path(store.path)
        records = json.loads(proposals_path.read_text(encoding="utf-8"))
        records[0]["expires_at"] = "2000-01-01T00:00:00+00:00"
        proposals_path.write_text(json.dumps(records), encoding="utf-8")

        ok, _, message = store.consume_approved(request.id, "current_time", {})

        self.assertFalse(ok)
        self.assertIn("expired", message)

    def test_approval_store_approve_and_reject(self):
        _, _, store = self.make_managed()
        approve_request = store.create_pending("web_search", {"query": "yes"}, orch_risk(), "yes")
        reject_request = store.create_pending("web_search", {"query": "no"}, orch_risk(), "no")

        ok, msg = store.approve(approve_request.id)
        self.assertTrue(ok, msg)
        ok, msg = store.reject(reject_request.id)
        self.assertTrue(ok, msg)

        self.assertEqual(store.get(approve_request.id).status, APPROVED)
        self.assertEqual(store.get(reject_request.id).status, REJECTED)

    def test_execute_approved_tool_runs_once(self):
        orch, _, store = self.make_managed()
        request = store.create_pending("current_time", {}, orch_risk(), "approved")
        ok, msg = store.approve(request.id)
        self.assertTrue(ok, msg)

        result = orch.execute_approved_tool(request.id)
        self.assertNotIn("WAITING_APPROVAL", result)
        self.assertEqual(store.get(request.id).status, EXECUTED)

        replay = orch.execute_approved_tool(request.id)
        self.assertIn("not approved", replay)

    def test_execute_approved_tool_rejects_hash_mismatch(self):
        orch, _, store = self.make_managed()
        request = store.create_pending("current_time", {}, orch_risk(), "approved")
        ok, msg = store.approve(request.id)
        self.assertTrue(ok, msg)

        result = orch.execute_approved_tool(request.id, args={"bogus": "tampered"})
        self.assertIn("does not match", result)
        self.assertEqual(store.get(request.id).status, APPROVED)

    def test_rejected_approval_does_not_execute(self):
        orch, _, store = self.make_managed()
        request = store.create_pending("current_time", {}, orch_risk(), "denied")
        ok, msg = store.reject(request.id)
        self.assertTrue(ok, msg)

        result = orch.execute_approved_tool(request.id)
        self.assertIn("not approved", result)
        self.assertEqual(store.get(request.id).status, REJECTED)

    def test_read_only_tool_executes_with_approval_store(self):
        orch, fake, store = self.make_managed(tool_call("current_time"), final("Done."))
        self.assertEqual(orch.respond("time"), "Done.")
        self.assertEqual(store.list(status=PENDING), [])
        self.assertIn("TOOL_RESULT [current_time]", fake.calls[1][-1]["content"])
        self.assertNotIn("WAITING_APPROVAL", fake.calls[1][-1]["content"])

    def test_approval_actions_are_not_model_tools(self):
        self.assertNotIn("approve_tool_call", REGISTRY)
        self.assertNotIn("approve_approval", REGISTRY)
        self.assertNotIn("approve_fact", REGISTRY)

    def test_step_limit(self):
        orch, _ = self.make(*[tool_call("current_time")] * 10)
        self.assertIn("ran out of steps", orch.respond("loop forever"))

    def test_remember_fact_proposes_until_human_approval(self):
        orch, _ = self.make(tool_call("remember_fact", text="likes dry humour"), final("Noted."))
        orch.respond("remember I like dry humour")
        self.assertNotIn("likes dry humour", self.memory.facts())
        self.assertNotIn("likes dry humour", orch._system_prompt())

        proposals = self.memory.fact_proposals(status="pending")
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0]["text"], "likes dry humour")

        ok, msg = self.memory.decide_fact_proposal(proposals[0]["id"], approve=True)
        self.assertTrue(ok, msg)
        self.assertIn("likes dry humour", self.memory.facts())
        self.assertIn("likes dry humour", orch._system_prompt())

    def test_history_persists_without_tool_traces(self):
        orch, _ = self.make(tool_call("current_time"), final("Done."))
        orch.respond("time?")
        roles = [m["role"] for m in self.memory.messages()]
        self.assertEqual(roles, ["user", "assistant"])

    def test_extract_json_nested_and_chatter(self):
        got = extract_json('Sure! {"action":"tool","tool":"x","args":{"a":{"b":1}}} done')
        self.assertEqual(got["args"]["a"]["b"], 1)

    def test_memory_first_positional_arg(self):
        # Claude lineage: Orchestrator(memory)
        orch = Orchestrator(self.memory)
        self.assertIs(orch.memory, self.memory)

    def test_execute_turn_stateless(self):
        orch, _ = self.make(final("ok"))
        history = [{"role": "user", "content": "hi"}]
        out = orch.execute_turn(history)
        self.assertEqual(out, "ok")
        # caller's history untouched; no persistent-memory writes
        self.assertEqual(history, [{"role": "user", "content": "hi"}])
        self.assertEqual(self.memory.messages(), [])

    def test_stop_on_approval_pauses_after_first_llm_call(self):
        orch, fake, store, ledger = self.make_managed_with_ledger(
            tool_call("web_search", query="blocked"),
            final("Should not run second LLM call."),
        )
        task = ledger.create_task("Search", realm="personal")
        seen_tools = []
        statuses = []

        out = orch.respond(
            "search",
            on_tool=lambda name, args, res: seen_tools.append((name, args, res)),
            status_callback=statuses.append,
            task_id=task.id,
            stop_on_approval=True,
        )

        self.assertTrue(out.startswith("WAITING_APPROVAL ["))
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(len(seen_tools), 1)
        self.assertEqual(seen_tools[0][0], "web_search")
        self.assertEqual(ledger.get_task(task.id).state, WAITING_APPROVAL)
        self.assertEqual(len(store.list(status=PENDING)), 1)
        stages = [
            event.payload["stage"]
            for event in ledger.list_events(task.id)
            if event.type == "worker.progress"
        ]
        self.assertEqual(stages, ["thinking", "tool"])
        self.assertNotIn("web_search finished; summarizing result...", statuses)

    def test_execute_turn_stop_on_approval_pauses_after_first_llm_call(self):
        orch, fake, store, ledger = self.make_managed_with_ledger(
            tool_call("web_search", query="blocked"),
            final("Should not run second LLM call."),
        )
        task = ledger.create_task("Search", realm="personal")

        out = orch.execute_turn(
            [{"role": "user", "content": "search"}],
            task_id=task.id,
            stop_on_approval=True,
        )

        self.assertTrue(out.startswith("WAITING_APPROVAL ["))
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(ledger.get_task(task.id).state, WAITING_APPROVAL)
        self.assertEqual(len(store.list(status=PENDING)), 1)


if __name__ == "__main__":
    unittest.main()
