import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.local_api import LocalPaimonApi  # noqa: E402
from core.local_server import dispatch_http, validate_loopback_bind  # noqa: E402
from core.managed_worker import build_managed_worker  # noqa: E402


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

    def build_api(self):
        managed = build_managed_worker(
            memory_dir=self.root / "memory",
            ledger_path=self.root / "ledger.json",
            approvals_path=self.root / "approvals.json",
            llm=FakeLLM([final("done")]),
        )
        return LocalPaimonApi(managed.worker, token="secret")

    def test_validate_loopback_bind_rejects_wildcard(self):
        with self.assertRaises(ValueError):
            validate_loopback_bind("0.0.0.0")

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


if __name__ == "__main__":
    unittest.main()
