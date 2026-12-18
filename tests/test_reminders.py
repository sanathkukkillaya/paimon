"""Offline tests for durable realm-local reminders, policy gating, and Windows scheduler/autostart."""
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import paimon  # noqa: E402
import pwa_server  # noqa: E402
from celestia.approvals import FileApprovalStore  # noqa: E402
from celestia.ledger import FileLedger  # noqa: E402
from celestia.policy import RiskTier, ToolPolicy  # noqa: E402
from celestia.reminders import (  # noqa: E402
    COMPLETED,
    DISMISSED,
    PENDING,
    TRIGGERED,
    ReminderStore,
    main as reminders_cli_main,
    parse_due_at,
)
from core import windows_scheduler  # noqa: E402
from core.memory import Memory  # noqa: E402
from core.orchestrator import Orchestrator  # noqa: E402
from core.workflows import run_daily_briefing  # noqa: E402
from tools import REGISTRY, reminders as reminder_tools  # noqa: E402


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)

    def get_response(self, _messages):
        return self.replies.pop(0)

    def stream_response(self, messages):
        yield self.get_response(messages)


class ReminderStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = ReminderStore(self.root / "reminders.json")

    def tearDown(self):
        reminder_tools.set_reminder_store(None)
        reminder_tools.set_memory(None)
        self.tmp.cleanup()

    def test_parse_due_at_supports_iso_and_relative_offsets(self):
        base = datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(parse_due_at("+30m", now=base), datetime(2026, 12, 18, 10, 30, 0, tzinfo=timezone.utc))
        self.assertEqual(parse_due_at("in 2 hours", now=base), datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(parse_due_at("2026-12-20T09:00:00Z", now=base), datetime(2026, 12, 20, 9, 0, 0, tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            parse_due_at("not-a-time", now=base)

    def test_add_run_due_recurring_and_transitions(self):
        t0 = datetime(2026, 12, 18, 9, 0, 0, tzinfo=timezone.utc)
        one_off = self.store.add("Submit expense report", "2026-12-18T09:30:00Z", realm="office", now=t0)
        daily = self.store.add("Standup", "2026-12-18T09:15:00Z", recurrence="daily", realm="office", now=t0)
        weekdays = self.store.add("Weekday check", "2026-12-18T09:15:00Z", recurrence="weekdays", realm="office", now=t0)

        # Before due time -> nothing runs
        self.assertEqual(self.store.run_due(now=t0), [])

        # At 10:00 UTC -> all three due; notification exceptions do not break state save
        notified = []

        def flaky_notify(item):
            notified.append(item.id)
            raise RuntimeError("toast unavailable")

        t1 = datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)
        triggered = self.store.run_due(now=t1, notify_fn=flaky_notify)
        self.assertEqual(len(triggered), 3)
        self.assertEqual(len(notified), 3)

        self.assertEqual(self.store.get(one_off.id).status, TRIGGERED)
        self.assertEqual(self.store.get(daily.id).status, PENDING)
        self.assertEqual(self.store.get(daily.id).due_at, "2026-12-19T09:15:00+00:00")
        # Dec 18, 2026 is Friday -> next weekday is Monday Dec 21, 2026
        self.assertEqual(self.store.get(weekdays.id).due_at, "2026-12-21T09:15:00+00:00")

        ok_comp, _, comp_item = self.store.complete(one_off.id, now=t1)
        self.assertTrue(ok_comp)
        self.assertEqual(comp_item.status, COMPLETED)

        ok_dis, _, dis_item = self.store.dismiss(daily.id, now=t1)
        self.assertTrue(ok_dis)
        self.assertEqual(dis_item.status, DISMISSED)

    def test_cli_runner_triggers_due_reminders(self):
        t_past = datetime(2020, 1, 1, 9, 0, 0, tzinfo=timezone.utc)
        self.store.add("Legacy task", "2020-01-01T09:05:00Z", now=t_past)
        buf = io.StringIO()
        with patch("sys.stdout", buf):
            rc = reminders_cli_main(["--data-dir", str(self.root), "--run-due"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["triggered_count"], 1)

    def test_reminder_tools_policy_tiers_and_orchestrator_gating(self):
        policy = ToolPolicy()
        self.assertIn("list_reminders", REGISTRY)
        self.assertEqual(policy.risk_for("list_reminders"), RiskTier.READ_ONLY)
        for mutating in ("add_reminder", "complete_reminder", "dismiss_reminder"):
            self.assertIn(mutating, REGISTRY)
            self.assertEqual(policy.risk_for(mutating), RiskTier.APPROVAL_REQUIRED)

        mem = Memory(self.root / "mem")
        ledger = FileLedger(self.root / "ledger.json")
        approvals = FileApprovalStore(self.root / "approvals.json", ledger=ledger)
        task = ledger.create_task("Schedule reminder", realm="personal")

        llm = FakeLLM([
            json.dumps({
                "action": "tool",
                "tool": "add_reminder",
                "args": {"title": "Call mom", "due_at": "+1h"},
            }),
        ])
        orch = Orchestrator(llm=llm, memory=mem, approval_store=approvals, ledger=ledger)
        reply = orch.execute_turn(
            [{"role": "user", "content": "Remind me to call mom in 1 hour"}],
            task_id=task.id,
            stop_on_approval=True,
        )
        self.assertIn("WAITING_APPROVAL", reply)
        pending_approvals = approvals.list(status="pending")
        self.assertEqual(len(pending_approvals), 1)
        self.assertEqual(pending_approvals[0].tool, "add_reminder")
        # Not yet added to ReminderStore before approval!
        self.assertEqual(ReminderStore(mem.dir / "reminders.json").list(), [])

        # Read-only list_reminders runs without approval
        llm2 = FakeLLM([
            json.dumps({"action": "tool", "tool": "list_reminders", "args": {"status": "pending"}}),
            json.dumps({"action": "final", "answer": "No reminders."}),
        ])
        orch2 = Orchestrator(llm=llm2, memory=mem, approval_store=approvals, ledger=ledger)
        reply2 = orch2.execute_turn([{"role": "user", "content": "list reminders"}], task_id=task.id, stop_on_approval=True)
        self.assertEqual(reply2, "No reminders.")

    def test_daily_briefing_surfaces_reminders(self):
        reminder_tools.set_reminder_store(self.store)
        self.store.add("Dentist appointment", "2099-01-01T10:00:00Z")
        briefing = run_daily_briefing()
        self.assertIn("Reminders:", briefing)
        self.assertIn("Dentist appointment", briefing)


class WindowsSchedulerTests(unittest.TestCase):
    def test_rejects_shell_metacharacters_and_invalid_names(self):
        with self.assertRaises(ValueError):
            windows_scheduler.build_task_name("personal;whoami", "tray")
        with self.assertRaises(ValueError):
            windows_scheduler.build_autostart_task_name("personal", "evil")
        with self.assertRaises(ValueError):
            windows_scheduler.build_schtasks_create_args(
                "Paimon-personal-test",
                ["python.exe", "arg&calc.exe"],
                schedule="ONLOGON",
            )

    def test_install_uninstall_status_autostart_and_reminder_runner_with_fake_runner(self):
        calls = []

        def fake_runner(args):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="SUCCESS", stderr="")

        repo_root = Path(__file__).resolve().parent.parent
        ok, msg = windows_scheduler.install_autostart(repo_root, target="tray", realm="personal", runner=fake_runner)
        self.assertTrue(ok, msg)
        self.assertEqual(calls[-1][0], "schtasks.exe")
        self.assertIn("/SC", calls[-1])
        self.assertIn("ONLOGON", calls[-1])
        self.assertIn("paimon.pyw", " ".join(calls[-1]))

        ok_pwa, msg_pwa = windows_scheduler.install_autostart(repo_root, target="pwa", realm="office", runner=fake_runner)
        self.assertTrue(ok_pwa, msg_pwa)
        self.assertIn("pwa_server.py --realm office", " ".join(calls[-1]))

        with tempfile.TemporaryDirectory() as tmp:
            ok_rem, msg_rem = windows_scheduler.install_reminder_runner_task(
                repo_root, realm="personal", data_dir=Path(tmp), interval_minutes=10, runner=fake_runner,
            )
            self.assertTrue(ok_rem, msg_rem)
            self.assertIn("celestia.reminders", " ".join(calls[-1]))
            self.assertIn("MINUTE", calls[-1])

        ok_st, _ = windows_scheduler.autostart_status(target="tray", realm="personal", runner=fake_runner)
        self.assertTrue(ok_st)
        ok_un, _ = windows_scheduler.uninstall_autostart(target="tray", realm="personal", runner=fake_runner)
        self.assertTrue(ok_un)
        ok_un_rem, _ = windows_scheduler.uninstall_reminder_runner_task(realm="personal", runner=fake_runner)
        self.assertTrue(ok_un_rem)

    def test_cli_autostart_requires_confirmation_and_never_auto_modifies(self):
        with patch("core.windows_scheduler.install_autostart") as mock_install:
            with patch("builtins.input", return_value="n"):
                rc = paimon.main(["--install-autostart"])
            self.assertEqual(rc, 0)
            mock_install.assert_not_called()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            (tmp_root / ".env.personal").write_text(
                "PAIMON_API_TOKEN=secret\nPAIMON_PWA_ENABLED=true\nPAIMON_TOKEN_AUTH_ENABLED=true\n",
                encoding="utf-8",
            )
            with patch.object(pwa_server, "ROOT", tmp_root), \
                 patch("core.windows_scheduler.install_autostart") as mock_install, \
                 patch("builtins.input", return_value="n"):
                rc = pwa_server.main(["--realm", "personal", "--install-autostart"])
            self.assertEqual(rc, 0)
            mock_install.assert_not_called()


if __name__ == "__main__":
    unittest.main()
