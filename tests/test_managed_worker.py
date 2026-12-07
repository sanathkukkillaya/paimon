import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.approvals import PENDING  # noqa: E402
from celestia.realm import OFFICE, RealmConfig, RealmValidationError  # noqa: E402
from celestia.worker import WorkerRequest  # noqa: E402
from core.managed_worker import build_managed_worker  # noqa: E402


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


class ManagedWorkerFactoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, fake):
        return build_managed_worker(
            memory_dir=self.root / "memory",
            ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json",
            allowed_tools=("current_time",),
            llm=fake,
        )

    def test_factory_uses_explicit_paths(self):
        fake = FakeLLM([final("done")])
        managed = self.build(fake)

        self.assertEqual(managed.memory.dir, self.root / "memory")
        self.assertEqual(managed.ledger.path, self.root / "ledger.json")
        self.assertEqual(managed.approval_store.path, self.root / "approvals.json")

    def test_factory_wires_default_allowed_tools(self):
        fake = FakeLLM([final("done")])
        managed = self.build(fake)

        managed.worker.submit(WorkerRequest(task_id="task-1", prompt="hello"))

        self.assertIn("current_time", fake.calls[0][0]["content"])
        self.assertNotIn("web_search", fake.calls[0][0]["content"])

    def test_factory_shares_ledger_with_approval_store(self):
        fake = FakeLLM([tool_call("web_search", query="blocked"), final("waiting")])
        managed = build_managed_worker(
            memory_dir=self.root / "memory",
            ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json",
            llm=fake,
        )

        managed.worker.submit(WorkerRequest(task_id="task-1", prompt="search"))

        pending = managed.approval_store.list(status=PENDING)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0].task_id, "task-1")
        self.assertTrue(managed.ledger.list_events("task-1"))

    def test_factory_validates_realm_config(self):
        fake = FakeLLM([final("unused")])
        unsafe_office = RealmConfig(
            name=OFFICE,
            env_file=self.root / ".env.office",
            data_dir=self.root / "office-data",
            skills_dir=self.root / "office-skills",
            allowed_apps_unrestricted=True,
        )

        with self.assertRaises(RealmValidationError):
            build_managed_worker(
                memory_dir=self.root / "memory",
                ledger_path=self.root / "ledger.json",
                approvals_path=self.root / "approvals.json",
                llm=fake,
                realm_config=unsafe_office,
            )


if __name__ == "__main__":
    unittest.main()
