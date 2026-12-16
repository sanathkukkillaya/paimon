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


if __name__ == "__main__":
    unittest.main()
