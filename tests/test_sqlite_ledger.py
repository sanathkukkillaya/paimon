"""Tests for SQLite WAL ledger/approvals upgrade, migration, and concurrency."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from celestia.approvals import APPROVED, EXECUTED, PENDING, REJECTED, FileApprovalStore  # noqa: E402
from celestia.ledger import COMPLETE, OPEN, WAITING_APPROVAL, FileLedger  # noqa: E402
from celestia.policy import RiskTier  # noqa: E402


class SqliteLedgerTests(unittest.TestCase):
    def test_wal_mode_and_windows_tempdir_cleanup_without_explicit_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = FileLedger(root / "celestia-ledger.db")
            approvals = FileApprovalStore(root / "approvals.db", ledger=ledger)

            self.assertEqual(ledger.journal_mode(), "wal")
            self.assertEqual(approvals.journal_mode(), "wal")

            task = ledger.create_task("Check WAL", realm="personal")
            req = approvals.create_pending("web_search", {"query": "paimon"}, RiskTier.APPROVAL_REQUIRED, task_id=task.id)
            ok, _ = approvals.approve(req.id)
            self.assertTrue(ok)
            consumed, _, _ = approvals.consume_approved(req.id, "web_search", {"query": "paimon"})
            self.assertTrue(consumed)
            self.assertEqual(ledger.get_task(task.id).state, WAITING_APPROVAL)
        # Exiting TemporaryDirectory without .close() must succeed cleanly on Windows.

    def test_one_time_json_to_sqlite_migration_for_ledger_and_approvals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy_ledger_json = root / "celestia-ledger.json"
            legacy_approvals_json = root / "approvals.json"

            legacy_ledger_json.write_text(
                json.dumps({
                    "tasks": [
                        {
                            "id": "t-legacy",
                            "title": "Legacy task",
                            "realm": "personal",
                            "state": COMPLETE,
                            "created_at": "2026-01-01T00:00:00+00:00",
                            "updated_at": "2026-01-01T00:05:00+00:00",
                            "client_key": "ck-1",
                        }
                    ],
                    "events": [
                        {
                            "id": "e-1",
                            "task_id": "t-legacy",
                            "type": "task.created",
                            "payload": {"title": "Legacy task", "realm": "personal"},
                            "created_at": "2026-01-01T00:00:00+00:00",
                            "sequence": 1,
                        },
                        {
                            "id": "e-2",
                            "task_id": "t-legacy",
                            "type": "worker.completed",
                            "payload": {"message": "migrated ok"},
                            "created_at": "2026-01-01T00:05:00+00:00",
                            "sequence": 2,
                        },
                    ],
                }),
                encoding="utf-8",
            )
            legacy_approvals_json.write_text(
                json.dumps([
                    {
                        "id": "a-legacy",
                        "tool": "web_search",
                        "args": {"query": "legacy"},
                        "args_hash": "hash-legacy",
                        "risk": RiskTier.APPROVAL_REQUIRED.value,
                        "status": PENDING,
                        "summary": "run web_search({'query': 'legacy'})",
                        "created_at": "2026-01-01T00:01:00+00:00",
                        "task_id": "t-legacy",
                        "decided_at": None,
                        "executed_at": None,
                        "expires_at": None,
                    }
                ]),
                encoding="utf-8",
            )

            # Open via .db paths (as RealmHostConfig does) and verify migration from sibling .json.
            ledger = FileLedger(root / "celestia-ledger.db")
            approvals = FileApprovalStore(root / "approvals.db", ledger=ledger)

            migrated_task = ledger.get_task("t-legacy")
            self.assertIsNotNone(migrated_task)
            self.assertEqual(migrated_task.state, COMPLETE)
            self.assertEqual(migrated_task.client_key, "ck-1")
            events = ledger.list_events("t-legacy")
            self.assertEqual([e.type for e in events], ["task.created", "worker.completed"])
            self.assertEqual(events[1].payload["message"], "migrated ok")

            migrated_appr = approvals.get("a-legacy")
            self.assertIsNotNone(migrated_appr)
            self.assertEqual(migrated_appr.status, PENDING)
            self.assertIsNone(migrated_appr.expires_at)

            # Mutate SQLite state and ensure reopening does NOT re-import stale JSON.
            ledger.create_task("Post-migration task", task_id="t-new")
            ok, _ = approvals.reject("a-legacy")
            self.assertTrue(ok)

            reopened_ledger = FileLedger(root / "celestia-ledger.json")
            reopened_approvals = FileApprovalStore(root / "approvals.json", ledger=reopened_ledger)
            self.assertIsNotNone(reopened_ledger.get_task("t-new"))
            self.assertEqual(reopened_approvals.get("a-legacy").status, REJECTED)
            self.assertEqual(len(reopened_ledger.list_tasks()), 2)

    def test_corrupt_legacy_json_does_not_crash_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ledger.json").write_text("{not valid json", encoding="utf-8")
            (root / "approvals.json").write_text("not-a-list", encoding="utf-8")

            ledger = FileLedger(root / "ledger.json")
            approvals = FileApprovalStore(root / "approvals.json", ledger=ledger)

            self.assertEqual(ledger.list_tasks(), [])
            self.assertEqual(approvals.list(), [])

    def test_concurrent_thread_idempotency_and_event_sequence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = FileLedger(root / "ledger.db")

            worker_count = 12
            barrier = threading.Barrier(worker_count)
            created_ids: list[str] = []
            errors: list[BaseException] = []
            lock = threading.Lock()

            def create_worker():
                try:
                    barrier.wait(timeout=5)
                    t = ledger.create_task("Idempotent", realm="personal", client_key="shared-key")
                    with lock:
                        created_ids.append(t.id)
                except BaseException as exc:  # noqa: BLE001
                    with lock:
                        errors.append(exc)

            threads = [threading.Thread(target=create_worker) for _ in range(worker_count)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)

            self.assertEqual(errors, [])
            self.assertEqual(len(created_ids), worker_count)
            self.assertEqual(len(set(created_ids)), 1)
            task_id = created_ids[0]
            self.assertEqual(len(ledger.list_tasks()), 1)

            # Now append events concurrently from 12 threads.
            append_barrier = threading.Barrier(worker_count)
            appended_seqs: list[int] = []

            def append_worker(idx: int):
                try:
                    append_barrier.wait(timeout=5)
                    ev = ledger.append_event(task_id, "worker.tick", {"idx": idx})
                    with lock:
                        appended_seqs.append(ev.sequence)
                except BaseException as exc:  # noqa: BLE001
                    with lock:
                        errors.append(exc)

            threads = [threading.Thread(target=append_worker, args=(i,)) for i in range(worker_count)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)

            self.assertEqual(errors, [])
            events = ledger.list_events(task_id)
            self.assertEqual([e.sequence for e in events], list(range(1, worker_count + 2)))
            self.assertEqual(sorted(appended_seqs), list(range(2, worker_count + 2)))

    def test_consume_approved_is_atomic_against_double_consume_thread_race(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = FileLedger(root / "ledger.db")
            approvals = FileApprovalStore(root / "approvals.db", ledger=ledger)

            task = ledger.create_task("Race test", task_id="task-race")
            req = approvals.create_pending("web_search", {"query": "race"}, RiskTier.APPROVAL_REQUIRED, task_id=task.id)
            ok, msg = approvals.approve(req.id)
            self.assertTrue(ok, msg)

            racers = 12
            barrier = threading.Barrier(racers)
            outcomes: list[bool] = []
            errors: list[BaseException] = []
            lock = threading.Lock()

            def racer():
                try:
                    barrier.wait(timeout=5)
                    consumed, _, _ = approvals.consume_approved(req.id, "web_search", {"query": "race"})
                    with lock:
                        outcomes.append(consumed)
                except BaseException as exc:  # noqa: BLE001
                    with lock:
                        errors.append(exc)

            threads = [threading.Thread(target=racer) for _ in range(racers)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)

            self.assertEqual(errors, [])
            self.assertEqual(outcomes.count(True), 1)
            self.assertEqual(outcomes.count(False), racers - 1)
            self.assertEqual(approvals.get(req.id).status, EXECUTED)
            executed_events = [e for e in ledger.list_events(task.id) if e.type == "approval.executed"]
            self.assertEqual(len(executed_events), 1)

    def test_decide_is_atomic_against_concurrent_approve_reject_race(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = FileLedger(root / "ledger.db")
            approvals = FileApprovalStore(root / "approvals.db", ledger=ledger)
            task = ledger.create_task("Decide race", task_id="task-decide")
            req = approvals.create_pending("web_search", {"query": "decide"}, RiskTier.APPROVAL_REQUIRED, task_id=task.id)

            racers = 10
            barrier = threading.Barrier(racers)
            results: list[tuple[bool, bool]] = []
            lock = threading.Lock()

            def racer(approve_flag: bool):
                barrier.wait(timeout=5)
                ok, _ = approvals.decide(req.id, approve=approve_flag)
                with lock:
                    results.append((ok, approve_flag))

            threads = [threading.Thread(target=racer, args=(i % 2 == 0,)) for i in range(racers)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)

            winners = [flag for ok, flag in results if ok]
            self.assertEqual(len(winners), 1)
            expected_status = APPROVED if winners[0] else REJECTED
            self.assertEqual(approvals.get(req.id).status, expected_status)

    def test_multiprocess_concurrent_writes_and_approval_consume_race(self):
        repo_root = str(Path(__file__).resolve().parent.parent)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger_path = root / "celestia-ledger.db"
            approvals_path = root / "approvals.db"

            ledger = FileLedger(ledger_path)
            approvals = FileApprovalStore(approvals_path, ledger=ledger)
            task = ledger.create_task("Cross-process", task_id="task-mp")
            req = approvals.create_pending("web_search", {"query": "mp"}, RiskTier.APPROVAL_REQUIRED, task_id=task.id)
            ok, _ = approvals.approve(req.id)
            self.assertTrue(ok)

            worker_script = (
                "import json, sys; "
                f"sys.path.insert(0, {repo_root!r}); "
                "from celestia.ledger import FileLedger; "
                "from celestia.approvals import FileApprovalStore; "
                "idx = int(sys.argv[1]); "
                f"ledger = FileLedger({str(ledger_path)!r}); "
                f"store = FileApprovalStore({str(approvals_path)!r}, ledger=ledger); "
                "idem = ledger.create_task('MP', realm='personal', client_key='mp-key'); "
                "ev = ledger.append_event('task-mp', 'worker.proc', {'idx': idx}); "
                "ok, _, _ = store.consume_approved(" + repr(req.id) + ", 'web_search', {'query': 'mp'}); "
                "print(json.dumps({'task_id': idem.id, 'seq': ev.sequence, 'consumed': ok}))"
            )

            proc_count = 6
            procs = [
                subprocess.Popen(
                    [sys.executable, "-c", worker_script, str(i)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for i in range(proc_count)
            ]
            outputs = []
            for p in procs:
                stdout, stderr = p.communicate(timeout=20)
                self.assertEqual(p.returncode, 0, f"worker failed: {stderr}")
                outputs.append(json.loads(stdout.strip().splitlines()[-1]))

            self.assertEqual(len({o["task_id"] for o in outputs}), 1)
            self.assertEqual(sum(1 for o in outputs if o["consumed"]), 1)
            proc_events = [e for e in ledger.list_events("task-mp") if e.type == "worker.proc"]
            self.assertEqual(len(proc_events), proc_count)
            self.assertEqual(approvals.get(req.id).status, EXECUTED)
            executed_events = [e for e in ledger.list_events("task-mp") if e.type == "approval.executed"]
            self.assertEqual(len(executed_events), 1)


if __name__ == "__main__":
    unittest.main()
