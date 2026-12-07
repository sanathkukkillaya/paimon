import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.ledger import COMPLETE, OPEN, WAITING_APPROVAL, FileLedger  # noqa: E402


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = FileLedger(Path(self.tmp.name) / "ledger.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_task_and_initial_event(self):
        task = self.ledger.create_task("Do the thing", realm="personal")

        self.assertEqual(task.title, "Do the thing")
        self.assertEqual(task.realm, "personal")
        self.assertEqual(task.state, OPEN)
        self.assertEqual(self.ledger.get_task(task.id).id, task.id)

        events = self.ledger.list_events(task.id)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].type, "task.created")
        self.assertEqual(events[0].sequence, 1)

    def test_client_key_is_idempotent_per_realm(self):
        first = self.ledger.create_task("First", realm="personal", client_key="abc")
        second = self.ledger.create_task("Second", realm="personal", client_key="abc")
        office = self.ledger.create_task("Office", realm="office", client_key="abc")

        self.assertEqual(first.id, second.id)
        self.assertNotEqual(first.id, office.id)
        self.assertEqual(second.title, "First")

    def test_append_events_preserves_order(self):
        task = self.ledger.create_task("Ordered")
        first = self.ledger.append_event(task.id, "worker.started", {"worker": "paimon"})
        second = self.ledger.append_event(task.id, "worker.finished", {"ok": True})

        events = self.ledger.list_events(task.id)
        self.assertEqual([e.sequence for e in events], [1, 2, 3])
        self.assertEqual(events[1].id, first.id)
        self.assertEqual(events[2].id, second.id)
        self.assertEqual(events[2].payload, {"ok": True})

    def test_set_task_state_records_event(self):
        task = self.ledger.create_task("Needs approval")
        updated = self.ledger.set_task_state(task.id, WAITING_APPROVAL, {"approval_id": "a1"})

        self.assertEqual(updated.state, WAITING_APPROVAL)
        self.assertEqual(self.ledger.get_task(task.id).state, WAITING_APPROVAL)
        events = self.ledger.list_events(task.id)
        self.assertEqual(events[-1].type, "task.state_changed")
        self.assertEqual(events[-1].payload["state"], WAITING_APPROVAL)
        self.assertEqual(events[-1].payload["approval_id"], "a1")

    def test_unknown_task_event_is_rejected(self):
        with self.assertRaises(ValueError):
            self.ledger.append_event("missing", "nope")

    def test_list_tasks_filters_by_realm(self):
        personal = self.ledger.create_task("Personal", realm="personal")
        self.ledger.create_task("Office", realm="office")
        self.ledger.set_task_state(personal.id, COMPLETE)

        personal_tasks = self.ledger.list_tasks(realm="personal")
        self.assertEqual(len(personal_tasks), 1)
        self.assertEqual(personal_tasks[0].state, COMPLETE)


if __name__ == "__main__":
    unittest.main()
