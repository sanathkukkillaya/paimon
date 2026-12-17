import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.approvals import EXECUTED, PENDING, FileApprovalStore  # noqa: E402
from celestia.ledger import COMPLETE, WAITING_APPROVAL, FileLedger  # noqa: E402
from celestia.policy import RiskTier  # noqa: E402
from celestia.worker import FAILED, RUNNING, ApprovalResume, WorkerRequest  # noqa: E402
from core.memory import Memory  # noqa: E402
from core.orchestrator import Orchestrator  # noqa: E402
from core.worker_adapter import PaimonWorkerAdapter  # noqa: E402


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


class PaimonWorkerAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.ledger = FileLedger(root / "ledger.json")
        self.store = FileApprovalStore(root / "approvals.json", ledger=self.ledger)
        self.memory = Memory(root / "memory")

    def tearDown(self):
        self.tmp.cleanup()

    def make_adapter(self, *replies):
        fake = FakeLLM(replies)
        orch = Orchestrator(fake, self.memory, approval_store=self.store, ledger=self.ledger)
        return PaimonWorkerAdapter(orch, self.ledger), fake

    def test_submit_creates_task_and_completes(self):
        adapter, _ = self.make_adapter(final("done"))

        result = adapter.submit(WorkerRequest(task_id="task-1", prompt="hello"))

        self.assertEqual(result.task_id, "task-1")
        self.assertEqual(result.state, COMPLETE)
        self.assertEqual(self.ledger.get_task("task-1").state, COMPLETE)
        self.assertIn("worker.completed", [event.type for event in adapter.events("task-1")])

    def test_submit_passes_allowed_tools_to_orchestrator(self):
        adapter, fake = self.make_adapter(final("ok"))

        adapter.submit(WorkerRequest(task_id="task-1", prompt="hello", allowed_tools=("current_time",)))

        self.assertIn("current_time", fake.calls[0][0]["content"])
        self.assertNotIn("web_search", fake.calls[0][0]["content"])

    def test_submit_waits_on_task_linked_approval(self):
        adapter, fake = self.make_adapter(tool_call("web_search", query="blocked"), final("waiting"))

        result = adapter.submit(WorkerRequest(task_id="task-1", prompt="search"))

        self.assertEqual(result.state, WAITING_APPROVAL)
        self.assertIn("WAITING_APPROVAL [", result.message)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(self.ledger.get_task("task-1").state, WAITING_APPROVAL)
        pending = self.store.list(status=PENDING)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].task_id, "task-1")

    def test_submit_does_not_overwrite_canceled_task_to_complete(self):
        adapter, fake = self.make_adapter(final("done"))
        original_get_response = fake.get_response

        def cancel_mid_turn(messages):
            adapter.cancel("task-1")
            return original_get_response(messages)

        fake.get_response = cancel_mid_turn

        result = adapter.submit(WorkerRequest(task_id="task-1", prompt="hello"))

        self.assertEqual(result.state, "canceled")
        self.assertEqual(self.ledger.get_task("task-1").state, "canceled")
        self.assertNotIn("worker.completed", [event.type for event in adapter.events("task-1")])

    def test_resume_approval_stops_after_one_llm_call_on_followup_approval(self):
        fake = FakeLLM([
            tool_call("web_search", query="follow-up"),
            final("Should not reach second LLM call."),
        ])
        orch = Orchestrator(
            fake, self.memory, approval_store=self.store, ledger=self.ledger,
        )
        orch._execute_tool = lambda _tool, _name, _args, _confirm: "initial search result"
        adapter = PaimonWorkerAdapter(orch, self.ledger)
        self.ledger.create_task("Search", task_id="task-1")
        self.ledger.append_event("task-1", "worker.input", {"prompt": "search"})
        initial = self.store.create_pending(
            "web_search", {"query": "first"}, RiskTier.APPROVAL_REQUIRED, task_id="task-1",
        )

        result = adapter.resume_approval(
            ApprovalResume(task_id="task-1", approval_id=initial.id, approved=True),
        )

        self.assertEqual(result.state, WAITING_APPROVAL)
        self.assertIn("WAITING_APPROVAL [", result.message)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(self.ledger.get_task("task-1").state, WAITING_APPROVAL)
        pending = self.store.list(status=PENDING)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].args, {"query": "follow-up"})
        self.assertNotIn("worker.completed", [event.type for event in adapter.events("task-1")])

    def test_status_reports_running_task(self):
        self.ledger.create_task("manual", task_id="task-1")
        self.ledger.set_task_state("task-1", RUNNING)
        adapter, _ = self.make_adapter(final("unused"))

        self.assertEqual(adapter.status("task-1").state, RUNNING)

    def test_resume_rejected_approval_cancels_task(self):
        adapter, _ = self.make_adapter(tool_call("web_search", query="blocked"), final("waiting"))
        adapter.submit(WorkerRequest(task_id="task-1", prompt="search"))
        approval = self.store.list(status=PENDING)[0]

        result = adapter.resume_approval(ApprovalResume(task_id="task-1", approval_id=approval.id, approved=False))

        self.assertEqual(result.state, "canceled")
        self.assertEqual(self.ledger.get_task("task-1").state, "canceled")

    def test_resume_rechecks_original_per_task_allowlist(self):
        # Construction-time access to web_search cannot widen a run whose
        # original per-task allowlist omitted it.
        fake = FakeLLM([final("unused")])
        orch = Orchestrator(
            fake, self.memory, allowed_tools=("current_time", "web_search"),
            approval_store=self.store, ledger=self.ledger,
        )
        orch._execute_tool = lambda _tool, _name, _args, _confirm: "search result"
        adapter = PaimonWorkerAdapter(orch, self.ledger, default_allowed_tools=("current_time", "web_search"))
        self.ledger.create_task("Search", task_id="task-1")
        self.ledger.append_event("task-1", "worker.input", {"prompt": "search", "allowed_tools": ["current_time"]})
        approval = self.store.create_pending(
            "web_search", {"query": "blocked"}, RiskTier.APPROVAL_REQUIRED, task_id="task-1",
        )

        result = adapter.resume_approval(ApprovalResume(task_id="task-1", approval_id=approval.id, approved=True))

        self.assertEqual(result.state, FAILED)
        self.assertIn("not allowed in this run", result.message)
        self.assertNotEqual(self.store.get(approval.id).status, EXECUTED)
        self.assertNotIn("search result", result.message)

    def test_submit_loads_prior_memory_and_persists_completed_turns(self):
        adapter, fake = self.make_adapter(final("Nice to meet you, Alice."), final("Your name is Alice."))

        first = adapter.submit(WorkerRequest(task_id="task-1", prompt="My name is Alice."))
        second = adapter.submit(WorkerRequest(task_id="task-2", prompt="What is my name?"))

        self.assertEqual(first.state, COMPLETE)
        self.assertEqual(second.state, COMPLETE)
        self.assertEqual(
            self.memory.messages(),
            [
                {"role": "user", "content": "My name is Alice."},
                {"role": "assistant", "content": "Nice to meet you, Alice."},
                {"role": "user", "content": "What is my name?"},
                {"role": "assistant", "content": "Your name is Alice."},
            ],
        )
        # Second LLM call sees prior turn before new user prompt (after system prompt).
        second_messages = fake.calls[1][1:]
        self.assertEqual(
            second_messages,
            [
                {"role": "user", "content": "My name is Alice."},
                {"role": "assistant", "content": "Nice to meet you, Alice."},
                {"role": "user", "content": "What is my name?"},
            ],
        )

    def test_waiting_canceled_and_failed_turns_do_not_pollute_memory(self):
        adapter, _ = self.make_adapter(tool_call("web_search", query="blocked"))
        waiting = adapter.submit(WorkerRequest(task_id="task-wait", prompt="search web"))
        self.assertEqual(waiting.state, WAITING_APPROVAL)
        self.assertEqual(self.memory.messages(), [])

        adapter2, fake2 = self.make_adapter(final("ignored"))
        orig = fake2.get_response

        def cancel_mid(messages):
            adapter2.cancel("task-cancel")
            return orig(messages)

        fake2.get_response = cancel_mid
        canceled = adapter2.submit(WorkerRequest(task_id="task-cancel", prompt="cancel me"))
        self.assertEqual(canceled.state, "canceled")
        self.assertEqual(self.memory.messages(), [])

        adapter3, fake3 = self.make_adapter()
        fake3.get_response = lambda _m: (_ for _ in ()).throw(RuntimeError("boom"))
        failed = adapter3.submit(WorkerRequest(task_id="task-fail", prompt="explode"))
        self.assertEqual(failed.state, FAILED)
        self.assertEqual(self.memory.messages(), [])

    def test_resume_approval_includes_prior_memory_and_saves_completed_turn(self):
        self.memory.add("user", "Remember we are researching solar panels.")
        self.memory.add("assistant", "Got it, solar panels.")

        fake = FakeLLM([final("Here is the solar panel summary.")])
        orch = Orchestrator(fake, self.memory, approval_store=self.store, ledger=self.ledger)
        orch._execute_tool = lambda _tool, _name, _args, _confirm: "solar search result"
        adapter = PaimonWorkerAdapter(orch, self.ledger)
        self.ledger.create_task("Search", task_id="task-1")
        self.ledger.append_event("task-1", "worker.input", {"prompt": "Look up efficiency stats."})
        approval = self.store.create_pending(
            "web_search", {"query": "solar panel efficiency"}, RiskTier.APPROVAL_REQUIRED, task_id="task-1",
        )

        result = adapter.resume_approval(ApprovalResume(task_id="task-1", approval_id=approval.id, approved=True))

        self.assertEqual(result.state, COMPLETE)
        sent = fake.calls[0][1:]
        self.assertEqual(sent[0], {"role": "user", "content": "Remember we are researching solar panels."})
        self.assertEqual(sent[1], {"role": "assistant", "content": "Got it, solar panels."})
        self.assertEqual(sent[2], {"role": "user", "content": "Look up efficiency stats."})
        self.assertEqual(
            self.memory.messages()[-2:],
            [
                {"role": "user", "content": "Look up efficiency stats."},
                {"role": "assistant", "content": "Here is the solar panel summary."},
            ],
        )

    def test_memory_messages_reloads_cross_process_writes_from_disk(self):
        reader = Memory(self.memory.dir)
        self.assertEqual(reader.messages(), [])

        writer = Memory(self.memory.dir)
        writer.add("user", "from child")
        writer.add("assistant", "reply from child")

        self.assertEqual(
            reader.messages(),
            [
                {"role": "user", "content": "from child"},
                {"role": "assistant", "content": "reply from child"},
            ],
        )

    def test_sessions_isolate_threads_and_auto_title_from_first_prompt(self):
        adapter, fake = self.make_adapter(
            final("Solaris noted."),
            final("Apollo noted."),
            final("You said Solaris."),
        )

        adapter.submit(WorkerRequest(
            task_id="t1", prompt="Project Solaris kickoff", metadata={"session_id": "chat-a"},
        ))
        adapter.submit(WorkerRequest(
            task_id="t2", prompt="Project Apollo kickoff", metadata={"session_id": "chat-b"},
        ))
        adapter.submit(WorkerRequest(
            task_id="t3", prompt="Which project?", metadata={"session_id": "chat-a"},
        ))

        sessions = self.memory.list_sessions()
        self.assertEqual({s["id"] for s in sessions}, {"chat-a", "chat-b"})
        self.assertEqual(self.memory.get_session("chat-a")["title"], "Project Solaris kickoff")
        self.assertEqual(self.memory.get_session("chat-b")["title"], "Project Apollo kickoff")
        # Third call in chat-a must only receive chat-a's prior messages, not chat-b's.
        third_prompt_msgs = fake.calls[2][1:]
        self.assertEqual(
            third_prompt_msgs,
            [
                {"role": "user", "content": "Project Solaris kickoff"},
                {"role": "assistant", "content": "Solaris noted."},
                {"role": "user", "content": "Which project?"},
            ],
        )

    def test_session_id_rejects_path_traversal(self):
        with self.assertRaises(ValueError):
            self.memory.create_session(session_id="../evil")
        with self.assertRaises(ValueError):
            self.memory.get_session("..\\evil")

    def test_resume_expired_approval_closes_pending_request_and_fails_task(self):
        adapter, _ = self.make_adapter(tool_call("web_search", query="blocked"))
        adapter.submit(WorkerRequest(task_id="task-exp", prompt="search", metadata={"session_id": "chat-a"}))
        approval = self.store.list(status=PENDING)[0]
        records = self.store._load()
        records[0]["expires_at"] = "2000-01-01T00:00:00+00:00"
        self.store._save(records)

        result = adapter.resume_approval(ApprovalResume(task_id="task-exp", approval_id=approval.id, approved=True))

        self.assertEqual(result.state, FAILED)
        self.assertIn("expired", result.message)
        self.assertEqual(self.store.list(status=PENDING), [])
        self.assertEqual(self.ledger.get_task("task-exp").state, FAILED)


if __name__ == "__main__":
    unittest.main()
