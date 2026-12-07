import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.approvals import PENDING, FileApprovalStore  # noqa: E402
from celestia.ledger import COMPLETE, WAITING_APPROVAL, FileLedger  # noqa: E402
from celestia.worker import RUNNING, ApprovalResume, WorkerRequest  # noqa: E402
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
        adapter, _ = self.make_adapter(tool_call("web_search", query="blocked"), final("waiting"))

        result = adapter.submit(WorkerRequest(task_id="task-1", prompt="search"))

        self.assertEqual(result.state, WAITING_APPROVAL)
        self.assertEqual(self.ledger.get_task("task-1").state, WAITING_APPROVAL)
        pending = self.store.list(status=PENDING)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].task_id, "task-1")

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


if __name__ == "__main__":
    unittest.main()
