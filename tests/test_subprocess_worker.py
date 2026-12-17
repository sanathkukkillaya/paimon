import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.approvals import EXECUTED  # noqa: E402
from celestia.ledger import CANCELED, COMPLETE, NEEDS_ATTENTION  # noqa: E402
from celestia.policy import RiskTier  # noqa: E402
from celestia.realm import RealmConfig  # noqa: E402
from celestia.worker import WorkerRequest  # noqa: E402
from core.realm_launcher import RealmHostConfig  # noqa: E402
from core.subprocess_worker import (  # noqa: E402
    SubprocessPaimonWorkerAdapter,
    build_realm_environment,
)


class FakeProcess:
    _next_pid = 42000

    def __init__(self, output, blocking=False):
        self.output = output
        self.returncode = None
        self.pid = FakeProcess._next_pid
        FakeProcess._next_pid += 1
        self.killed = threading.Event()
        self.blocking = blocking

    def poll(self):
        return self.returncode

    def communicate(self, _input=None, timeout=None):
        self.input = _input
        if self.blocking:
            if not self.killed.wait(timeout):
                raise TimeoutError("test process remained active")
            return "", "terminated"
        self.returncode = 0
        return json.dumps(self.output), ""

    def kill(self):
        self.returncode = -9
        self.killed.set()


class SubprocessWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        repo_root = Path(__file__).resolve().parent.parent
        self.config = RealmHostConfig(
            root=repo_root,
            realm=RealmConfig(
                name="personal",
                env_file=root / ".env.personal",
                data_dir=root / "data-personal",
                skills_dir=root / "skills-personal",
            ),
            memory_dir=root / "data-personal" / "memory",
            ledger_path=root / "data-personal" / "ledger.json",
            approvals_path=root / "data-personal" / "approvals.json",
            api_token="test-token",
            allowed_tools=("current_time",),
        )
        self.processes = []

    def tearDown(self):
        self.tmp.cleanup()

    def factory(self, output=None, blocking=False):
        def create(command, **kwargs):
            self.last_command = command
            self.last_kwargs = kwargs
            process = FakeProcess(output or {"state": COMPLETE, "message": "done"}, blocking=blocking)
            self.processes.append(process)
            return process
        return create

    def test_realm_environment_clears_inherited_credentials_and_sets_paths(self):
        root = Path(self.tmp.name).resolve()
        env = build_realm_environment(self.config, {
            "PATH": "system-path", "LLM_API_KEY": "parent-secret", "GROQ_API_KEY": "parent-secret",
            "ALLOWED_APPS": "*", "PAIMON_APPROVAL_EXPIRY_SECONDS": "10", "KEEP_ME": "yes",
        })

        self.assertEqual(env["PATH"], "system-path")
        self.assertEqual(env["KEEP_ME"], "yes")
        self.assertNotIn("LLM_API_KEY", env)
        self.assertNotIn("GROQ_API_KEY", env)
        self.assertNotIn("ALLOWED_APPS", env)
        self.assertNotIn("PAIMON_APPROVAL_EXPIRY_SECONDS", env)
        self.assertEqual(Path(env["PAIMON_ENV_FILE"]).resolve(), root / ".env.personal")
        self.assertEqual(Path(env["PAIMON_DATA_DIR"]).resolve(), root / "data-personal")
        self.assertEqual(Path(env["PAIMON_SKILLS_DIR"]).resolve(), root / "skills-personal")

    def test_task_runs_in_realm_child_and_returns_durable_state(self):
        adapter = SubprocessPaimonWorkerAdapter(self.config, popen_factory=self.factory())

        result = adapter.submit(WorkerRequest(task_id="task-1", prompt="hello", realm="personal"))

        self.assertEqual(result.state, COMPLETE)
        self.assertEqual(adapter.status("task-1").state, COMPLETE)
        self.assertEqual(self.last_command[-1], "--celestia-worker")
        self.assertEqual(self.last_kwargs["env"]["PAIMON_MANAGED_WORKER"], "1")

    def test_task_rejects_realm_mismatch(self):
        adapter = SubprocessPaimonWorkerAdapter(self.config, popen_factory=self.factory())

        result = adapter.submit(WorkerRequest(task_id="task-1", prompt="hello", realm="office"))

        self.assertEqual(result.state, "failed")
        self.assertEqual(self.processes, [])

    def test_tool_request_cannot_expand_realm_allowlist(self):
        adapter = SubprocessPaimonWorkerAdapter(self.config, popen_factory=self.factory())

        adapter.submit(WorkerRequest(
            task_id="task-1", prompt="hello", realm="personal", allowed_tools=("web_search", "current_time")
        ))

        request = json.loads(self.processes[0].input)
        self.assertEqual(request["request"]["allowed_tools"], ["current_time"])

    def test_process_death_after_approval_consumed_requires_attention_not_retry(self):
        adapter = SubprocessPaimonWorkerAdapter(self.config)
        adapter.ledger.create_task("Approval", task_id="task-crash")
        approval = adapter.approvals.create_pending("current_time", {}, RiskTier.APPROVAL_REQUIRED, task_id="task-crash")
        ok, message = adapter.approvals.approve(approval.id)
        self.assertTrue(ok, message)
        records = adapter.approvals._load()
        for record in records:
            if record.get("id") == approval.id:
                record["status"] = EXECUTED
        adapter.approvals._save(records)

        class CrashedProcess(FakeProcess):
            def communicate(self, _input=None, timeout=None):
                self.returncode = -9
                return "", "terminated"

        adapter._popen_factory = lambda _command, **_kwargs: CrashedProcess(None)
        result = adapter._run_child("task-crash", {}, approval_id=approval.id)

        self.assertEqual(result.state, NEEDS_ATTENTION)
        self.assertEqual(adapter.ledger.get_task("task-crash").state, NEEDS_ATTENTION)
        self.assertEqual(adapter.approvals.get(approval.id).status, EXECUTED)

    def test_cancel_kills_active_process_and_records_canceled_state(self):
        adapter = SubprocessPaimonWorkerAdapter(self.config, popen_factory=self.factory(blocking=True))
        results = []
        runner = threading.Thread(target=lambda: results.append(
            adapter.submit(WorkerRequest(task_id="task-cancel", prompt="wait", realm="personal"))
        ))
        runner.start()
        for _ in range(100):
            if self.processes:
                break
            threading.Event().wait(0.01)
        with patch.object(adapter, "_kill_process_tree", side_effect=lambda process: process.kill()):
            canceled = adapter.cancel("task-cancel")
        runner.join(timeout=2)

        self.assertFalse(runner.is_alive())
        self.assertEqual(canceled.state, CANCELED)
        self.assertEqual(results[0].state, CANCELED)
        self.assertEqual(adapter.status("task-cancel").state, CANCELED)

    def test_subprocess_worker_exposes_realm_scoped_memory(self):
        adapter = SubprocessPaimonWorkerAdapter(self.config, popen_factory=self.factory())
        adapter.memory.add("user", "hello realm")
        self.assertEqual(adapter.memory.dir, self.config.memory_dir)
        self.assertEqual(adapter.memory.messages(), [{"role": "user", "content": "hello realm"}])

    def test_submit_records_session_id_and_expired_approval_fails_cleanly(self):
        adapter = SubprocessPaimonWorkerAdapter(self.config, popen_factory=self.factory())
        adapter.submit(WorkerRequest(
            task_id="task-sess", prompt="hello", realm="personal", metadata={"session_id": "sess-1"},
        ))
        events = adapter.events("task-sess")
        input_events = [e for e in events if e.type == "worker.input"]
        self.assertEqual(len(input_events), 1)
        self.assertEqual(input_events[0].payload.get("session_id"), "sess-1")

        expired = adapter.approvals.create_pending(
            "current_time", {}, RiskTier.APPROVAL_REQUIRED, task_id="task-sess", expiry_seconds=-1,
        )
        from celestia.worker import ApprovalResume
        resumed = adapter.resume_approval(ApprovalResume(task_id="task-sess", approval_id=expired.id, approved=True))
        self.assertEqual(resumed.state, "failed")
        self.assertIn("expired", resumed.message)
        self.assertEqual(adapter.approvals.list(status="pending"), [])


if __name__ == "__main__":
    unittest.main()
