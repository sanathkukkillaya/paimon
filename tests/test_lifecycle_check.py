"""Offline unit tests for scripts/lifecycle_check.py."""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import lifecycle_check  # noqa: E402


def _make_args(approvals_file: Path | None = None, poll_interval: float = 10.0) -> argparse.Namespace:
    return argparse.Namespace(
        base_url="http://127.0.0.1:8765",
        token="test-token",
        realm="personal",
        approval_prompt="Use web_search",
        long_task_prompt="Long task",
        approvals_file=approvals_file,
        llm_profile="test",
        model="fake",
        report=Path("unused-report.md"),
        scenario_timeout=60.0,
        start_timeout=30.0,
        request_timeout=30.0,
        poll_interval=poll_interval,
        max_expiry_wait=30.0,
        expiry_grace=0.0,
    )


class LifecycleCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.approvals_path = Path(self.tmp.name) / "approvals.json"
        self.approvals_path.write_text("[]", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _make_check(self, approvals_file: Path | None = None, poll_interval: float = 10.0) -> lifecycle_check.LifecycleCheck:
        return lifecycle_check.LifecycleCheck(_make_args(approvals_file=approvals_file, poll_interval=poll_interval))

    def test_pending_approval_polls_approvals_fast_and_throttles_task_gets(self):
        check = self._make_check(poll_interval=10.0)
        now = [0.0]
        sleeps: list[float] = []
        calls: list[tuple[str, str]] = []

        def fake_monotonic() -> float:
            return now[0]

        def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        approval_polls = 0

        def fake_expect(method: str, path: str, body: dict | None = None) -> dict:
            nonlocal approval_polls
            calls.append((method, path))
            if path == "/approvals":
                approval_polls += 1
                if approval_polls >= 4:
                    return {"approvals": [{"approval_id": "appr-1", "task_id": "task-1"}]}
                return {"approvals": []}
            if path == "/tasks/task-1":
                state = "waiting_approval" if approval_polls >= 4 else "running"
                return {"task": {"id": "task-1", "state": state}}
            raise AssertionError(f"unexpected request: {method} {path}")

        try:
            with patch.object(check, "expect", side_effect=fake_expect), \
                 patch.object(lifecycle_check.time, "monotonic", side_effect=fake_monotonic), \
                 patch.object(lifecycle_check.time, "sleep", side_effect=fake_sleep):
                found = check.pending_approval("task-1", deadline=30.0)
        finally:
            check.close()

        self.assertEqual(found["approval_id"], "appr-1")
        self.assertEqual(sleeps, [2.5, 2.5, 2.5])
        approvals_calls = [c for c in calls if c == ("GET", "/approvals")]
        task_calls = [c for c in calls if c == ("GET", "/tasks/task-1")]
        self.assertEqual(len(approvals_calls), 4)
        # First tick checks task state, ticks at 2.5s and 5.0s do not, then wait_state checks once.
        self.assertEqual(len(task_calls), 2)

    def test_scenario_approval_resume_raises_clear_error_on_failed_resume(self):
        check = self._make_check()
        done_future: concurrent.futures.Future = concurrent.futures.Future()
        done_future.set_result({"task": {"id": "t-1", "state": "waiting_approval"}})

        def fake_request(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
            if method == "POST" and path == "/approvals/appr-1":
                return 200, {"task": {"id": "t-1", "state": "failed", "message": "approval expired"}}
            raise AssertionError(f"unexpected request: {method} {path}")

        try:
            with patch.object(check, "start_task", return_value=done_future), \
                 patch.object(check, "pending_approval", return_value={"approval_id": "appr-1", "task_id": "t-1"}), \
                 patch.object(check, "get_task", return_value={"id": "t-1", "state": "waiting_approval"}), \
                 patch.object(check, "request", side_effect=fake_request):
                with self.assertRaises(AssertionError) as ctx:
                    check.scenario_approval_resume()
        finally:
            check.close()

        self.assertIn("approval resume ended in 'failed': approval expired", str(ctx.exception))

    def test_missing_approval_record_includes_approvals_file_hint_across_assertions(self):
        check = self._make_check(approvals_file=self.approvals_path)

        try:
            # 1) assert_consumption
            events_consumed = [
                {"type": "approval.executed", "payload": {"approval_id": "appr-missing", "status": "executed"}},
                {"type": "worker.approved_tool_result", "payload": {"approval_id": "appr-missing"}},
            ]
            with patch.object(check, "get_events", return_value=events_consumed):
                with self.assertRaises(AssertionError) as ctx:
                    check.assert_consumption("task-1", "appr-missing")
            self.assertIn(f"(checked {self.approvals_path})", str(ctx.exception))

            # 2) scenario_rejection
            done_future: concurrent.futures.Future = concurrent.futures.Future()
            done_future.set_result({})
            with patch.object(check, "start_task", return_value=done_future), \
                 patch.object(check, "pending_approval", return_value={"approval_id": "appr-missing", "task_id": "task-2"}), \
                 patch.object(check, "request", return_value=(200, {"task": {"state": "canceled"}})), \
                 patch.object(check, "get_events", return_value=[]):
                with self.assertRaises(AssertionError) as ctx:
                    check.scenario_rejection()
            self.assertIn(f"(checked {self.approvals_path})", str(ctx.exception))

            # 3) scenario_expiry
            expires_at = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
            with patch.object(check, "start_task", return_value=done_future), \
                 patch.object(check, "pending_approval", return_value={
                     "approval_id": "appr-missing", "task_id": "task-3", "expires_at": expires_at,
                 }), \
                 patch.object(lifecycle_check.time, "sleep"), \
                 patch.object(check, "request", return_value=(200, {"task": {"state": "failed"}})), \
                 patch.object(check, "get_events", return_value=[]):
                with self.assertRaises(AssertionError) as ctx:
                    check.scenario_expiry()
            self.assertIn(f"(checked {self.approvals_path})", str(ctx.exception))

            # 3b) scenario_expiry cleanup check when first record exists as 'pending' but disappears/is missing on cleanup
            self.approvals_path.write_text(json.dumps([{"id": "appr-pending", "status": "pending"}]), encoding="utf-8")

            def fake_expiry_requests(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
                if body and body.get("approved") is True:
                    return 200, {"task": {"state": "failed"}}
                self.approvals_path.write_text("[]", encoding="utf-8")
                return 200, {"task": {"state": "canceled"}}

            with patch.object(check, "start_task", return_value=done_future), \
                 patch.object(check, "pending_approval", return_value={
                     "approval_id": "appr-pending", "task_id": "task-3", "expires_at": expires_at,
                 }), \
                 patch.object(lifecycle_check.time, "sleep"), \
                 patch.object(check, "request", side_effect=fake_expiry_requests), \
                 patch.object(check, "get_events", return_value=[]):
                with self.assertRaises(AssertionError) as ctx:
                    check.scenario_expiry()
            self.assertIn(f"(checked {self.approvals_path})", str(ctx.exception))
        finally:
            check.close()

    def test_request_retries_on_http_429_with_backoff(self):
        check = self._make_check()
        sleeps: list[float] = []

        class FakeResponse:
            def __init__(self, status_code: int, payload: dict):
                self.status_code = status_code
                self._payload = payload
                self.text = json.dumps(payload)

            def json(self) -> dict:
                return self._payload

        responses = iter([
            FakeResponse(429, {"error": "rate limit exceeded"}),
            FakeResponse(429, {"error": "rate limit exceeded"}),
            FakeResponse(200, {"approvals": []}),
        ])

        try:
            with patch.object(check.client, "request", side_effect=lambda *_a, **_kw: next(responses)), \
                 patch.object(lifecycle_check.time, "sleep", side_effect=sleeps.append):
                status, payload = check.request("GET", "/approvals")
        finally:
            check.close()

        self.assertEqual(status, 200)
        self.assertEqual(payload, {"approvals": []})
        self.assertEqual(sleeps, [2.0, 4.0])

    def test_approval_record_status_reads_sqlite_store(self):
        from celestia.approvals import FileApprovalStore
        from celestia.policy import RiskTier

        db_path = Path(self.tmp.name) / "approvals.db"
        store = FileApprovalStore(db_path)
        req = store.create_pending("web_search", {"query": "sql"}, RiskTier.APPROVAL_REQUIRED)
        ok, _ = store.approve(req.id)
        self.assertTrue(ok)
        ok, _, _ = store.consume_approved(req.id, "web_search", {"query": "sql"})
        self.assertTrue(ok)

        check_db = self._make_check(approvals_file=db_path)
        check_json = self._make_check(approvals_file=Path(self.tmp.name) / "approvals.json")
        try:
            self.assertEqual(check_db.approval_record_status(req.id), "executed")
            self.assertEqual(check_json.approval_record_status(req.id), "executed")
            self.assertIsNone(check_db.approval_record_status("missing-id"))
        finally:
            check_db.close()
            check_json.close()


if __name__ == "__main__":
    unittest.main()
