import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.realm import OFFICE, PERSONAL, RealmValidationError  # noqa: E402
from core.realm_launcher import (  # noqa: E402
    build_local_realm_api,
    build_managed_realm_worker,
    build_realm_host_config,
    validate_realm_hosts,
)


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)

    def get_response(self, _messages):
        return self.replies.pop(0)

    def stream_response(self, messages):
        yield self.get_response(messages)


def final(text):
    return json.dumps({"action": "final", "answer": text})


class RealmLauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_builds_separate_personal_and_office_paths(self):
        personal = build_realm_host_config(root=self.root, realm_name=PERSONAL, api_token="p")
        office = build_realm_host_config(root=self.root, realm_name=OFFICE, api_token="o")

        validate_realm_hosts([personal, office])

        self.assertNotEqual(personal.realm.env_file, office.realm.env_file)
        self.assertNotEqual(personal.realm.data_dir, office.realm.data_dir)
        self.assertNotEqual(personal.realm.skills_dir, office.realm.skills_dir)

    def test_rejects_unsafe_office_app_config(self):
        with self.assertRaises(RealmValidationError):
            build_realm_host_config(
                root=self.root,
                realm_name=OFFICE,
                api_token="o",
                allowed_apps_unrestricted=True,
            )

    def test_managed_realm_worker_uses_realm_paths(self):
        config = build_realm_host_config(root=self.root, realm_name=PERSONAL, api_token="p")

        managed = build_managed_realm_worker(config, llm=FakeLLM([final("done")]))

        self.assertEqual(managed.memory.dir, config.memory_dir)
        self.assertEqual(managed.ledger.path, config.ledger_path)
        self.assertEqual(managed.approval_store.path, config.approvals_path)

    def test_local_realm_api_uses_configured_token(self):
        config = build_realm_host_config(root=self.root, realm_name=PERSONAL, api_token="p")
        api = build_local_realm_api(config, llm=FakeLLM([final("done")]))

        unauthorized = api.handle("GET", "/tasks/task-1", headers={"Authorization": "Bearer wrong"})
        authorized = api.handle("GET", "/tasks/task-1", headers={"Authorization": "Bearer p"})

        self.assertEqual(unauthorized.status, 401)
        self.assertNotEqual(authorized.status, 401)


if __name__ == "__main__":
    unittest.main()
