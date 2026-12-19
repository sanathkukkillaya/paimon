"""Exercise the managed-worker lifecycle through its authenticated local API.

The approval-triggering prompts are configurable because model tool selection
varies by provider. Configure a short realm-local approval expiry with
PAIMON_APPROVAL_EXPIRY_SECONDS, then restart that realm's API before running.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import uuid4

try:
    import httpx
except ImportError as exc:  # pragma: no cover - clear install hint for direct script use
    raise SystemExit("httpx is required; install the project requirements first") from exc


@dataclass
class Result:
    name: str
    status: str
    detail: str


class LifecycleCheck:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.base_url = args.base_url.rstrip("/")
        self.api_prefix = self.base_url if self.base_url.endswith("/api") else self.base_url + "/api"
        self.realm = args.realm
        self.client = httpx.Client(
            headers={"Authorization": f"Bearer {args.token}"},
            timeout=httpx.Timeout(args.request_timeout),
        )
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)
        self.results: list[Result] = []
        self.run_id = f"lc-{int(time.time())}-{uuid4().hex[:8]}"

    _RATE_LIMIT_BACKOFFS = (2.0, 4.0, 8.0, 15.0)

    def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        for attempt in range(len(self._RATE_LIMIT_BACKOFFS) + 1):
            response = self.client.request(method, self.api_prefix + path, json=body)
            try:
                payload = response.json()
            except ValueError:
                payload = {"error": response.text[:500]}
            if response.status_code != 429 or attempt >= len(self._RATE_LIMIT_BACKOFFS):
                return response.status_code, payload
            time.sleep(self._RATE_LIMIT_BACKOFFS[attempt])
        return response.status_code, payload

    def expect(self, method: str, path: str, body: dict | None = None) -> dict:
        status, payload = self.request(method, path, body)
        if status < 200 or status >= 300:
            raise RuntimeError(f"{method} {path} returned HTTP {status}: {payload.get('error', payload)}")
        return payload

    def task_id(self, scenario: str) -> str:
        return f"{self.run_id}-{scenario}"

    def start_task(self, task_id: str, prompt: str) -> concurrent.futures.Future:
        return self.pool.submit(
            self.expect,
            "POST",
            "/tasks",
            {"task_id": task_id, "realm": self.realm, "prompt": prompt},
        )

    def get_task(self, task_id: str) -> dict:
        return self.expect("GET", f"/tasks/{quote(task_id, safe='')}")["task"]

    def get_events(self, task_id: str) -> list[dict]:
        return self.expect("GET", f"/tasks/{quote(task_id, safe='')}/events")["events"]

    def pending_approval(self, task_id: str, deadline: float) -> dict:
        approval_interval = min(self.args.poll_interval, 2.5)
        task_interval = max(self.args.poll_interval, 5.0)
        last_task_check: float | None = None
        while time.monotonic() < deadline:
            pending = self.expect("GET", "/approvals").get("approvals", [])
            found = next((item for item in pending if item.get("task_id") == task_id), None)
            if found:
                # The approval record is persisted just before the ledger state
                # changes, so observing it can race the WAITING_APPROVAL write.
                self.wait_state(task_id, {"waiting_approval"}, deadline, poll_interval=min(approval_interval, 1.0))
                return found
            now = time.monotonic()
            if last_task_check is None or (now - last_task_check) >= task_interval:
                last_task_check = now
                task = self.get_task(task_id)
                if task.get("message") != "unknown task":
                    state = task.get("state")
                    if state in {"complete", "failed", "canceled", "needs_attention"}:
                        raise RuntimeError(f"task reached {state} before requesting approval")
            time.sleep(approval_interval)
        raise TimeoutError("timed out waiting for an approval request")

    def wait_state(self, task_id: str, wanted: set[str], deadline: float, poll_interval: float | None = None) -> dict:
        interval = self.args.poll_interval if poll_interval is None else poll_interval
        last = "unknown"
        while time.monotonic() < deadline:
            task = self.get_task(task_id)
            last = str(task.get("state"))
            if last in wanted:
                return task
            time.sleep(interval)
        raise TimeoutError(f"task did not reach {sorted(wanted)}; last state was {last}")

    def approval_record_status(self, approval_id: str) -> str | None:
        if self.args.approvals_file is None:
            return None
        target = self.args.approvals_file
        sqlite_path = target if target.suffix.lower() in {".db", ".sqlite", ".sqlite3"} else target.with_suffix(".db")
        if target.suffix.lower() in {".db", ".sqlite", ".sqlite3"} or sqlite_path.is_file():
            if not sqlite_path.is_file():
                raise RuntimeError(f"could not read approval store: file not found: {sqlite_path}")
            conn = None
            try:
                conn = sqlite3.connect(str(sqlite_path), timeout=5.0)
                conn.execute("PRAGMA busy_timeout = 5000")
                row = conn.execute("SELECT status FROM approvals WHERE id = ?", (approval_id,)).fetchone()
                return str(row[0]) if row else None
            except sqlite3.Error as exc:
                raise RuntimeError(f"could not read approval store: {exc}") from exc
            finally:
                if conn is not None:
                    conn.close()
        try:
            records = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"could not read approval store: {exc}") from exc
        record = next((row for row in records if row.get("id") == approval_id), None)
        return str(record.get("status")) if record else None

    def _checked_file_hint(self, record_status: str | None) -> str:
        if record_status is None and self.args.approvals_file:
            return f" (checked {self.args.approvals_file})"
        return ""

    def assert_consumption(self, task_id: str, approval_id: str) -> None:
        events = self.get_events(task_id)
        consumed = [e for e in events if e.get("type") == "approval.executed"]
        results = [e for e in events if e.get("type") == "worker.approved_tool_result"
                   and e.get("payload", {}).get("approval_id") == approval_id]
        consumed_for_approval = [e for e in consumed
                                 if e.get("payload", {}).get("approval_id") == approval_id]
        if len(consumed) != 1 or len(consumed_for_approval) != 1 or consumed_for_approval[0].get("payload", {}).get("status") != "executed":
            raise AssertionError(f"expected exactly one approval execution for the task and it to be {approval_id}; got {len(consumed)}")
        if len(results) != 1:
            raise AssertionError(f"expected one approved tool result event; got {len(results)}")
        record_status = self.approval_record_status(approval_id)
        if self.args.approvals_file and record_status != "executed":
            hint = self._checked_file_hint(record_status)
            raise AssertionError(f"approval record status was {record_status!r}, expected 'executed'{hint}")

    def scenario_approval_resume(self) -> str:
        task_id = self.task_id("approve")
        future = self.start_task(task_id, self.args.approval_prompt)
        approval = self.pending_approval(task_id, time.monotonic() + self.args.scenario_timeout)
        if self.get_task(task_id).get("state") != "waiting_approval":
            raise AssertionError("task did not enter waiting_approval")
        status, payload = self.request("POST", f"/approvals/{quote(approval['approval_id'], safe='')}",
                                       {"task_id": task_id, "approved": True})
        if status != 200:
            raise RuntimeError(f"approval resume returned HTTP {status}")
        task_payload = payload.get("task", {})
        final = task_payload.get("state")
        if final == "running":
            task_payload = self.wait_state(
                task_id,
                {"complete", "failed", "canceled", "waiting_approval", "needs_attention"},
                time.monotonic() + self.args.scenario_timeout,
            )
            final = task_payload.get("state")
        if final in {"failed", "canceled", "needs_attention"}:
            raise AssertionError(
                f"approval resume ended in {final!r}: {task_payload.get('message', '')}"
            )
        if future.done():
            future.result()
        self.assert_consumption(task_id, approval["approval_id"])
        if final == "complete":
            return "approved tool executed exactly once; task completed"
        if final == "waiting_approval":
            events = self.get_events(task_id)
            follow_up = [e for e in events if e.get("type") == "approval.requested"
                         and e.get("payload", {}).get("approval_id") != approval["approval_id"]]
            if follow_up:
                follow_up_id = follow_up[-1].get("payload", {}).get("approval_id")
                status, payload = self.request(
                    "POST", f"/approvals/{quote(str(follow_up_id), safe='')}",
                    {"task_id": task_id, "approved": False},
                )
                if status != 200 or payload.get("task", {}).get("state") != "canceled":
                    raise RuntimeError(f"could not reject model follow-up approval for cleanup: {payload}")
                return ("approved tool executed exactly once and its result was recorded; "
                        "the model requested a separate follow-up tool; the runner rejected it for cleanup")
        raise AssertionError(f"approved tool executed, but task ended in {final!r}")

    def scenario_rejection(self) -> None:
        task_id = self.task_id("reject")
        future = self.start_task(task_id, self.args.approval_prompt)
        approval = self.pending_approval(task_id, time.monotonic() + self.args.scenario_timeout)
        status, payload = self.request("POST", f"/approvals/{quote(approval['approval_id'], safe='')}",
                                       {"task_id": task_id, "approved": False})
        if status != 200 or payload.get("task", {}).get("state") != "canceled":
            raise AssertionError(f"rejection did not cleanly cancel the task: {payload}")
        if future.done():
            future.result()
        events = self.get_events(task_id)
        if any(e.get("type") in {"approval.executed", "worker.approved_tool_result"} for e in events):
            raise AssertionError("rejected tool appears to have executed")
        if self.args.approvals_file:
            record_status = self.approval_record_status(approval["approval_id"])
            if record_status != "rejected":
                hint = self._checked_file_hint(record_status)
                raise AssertionError(f"approval record status was {record_status!r}, expected 'rejected'{hint}")

    def scenario_cancellation(self) -> None:
        task_id = self.task_id("cancel")
        future = self.start_task(task_id, self.args.long_task_prompt)
        deadline = time.monotonic() + self.args.start_timeout
        while time.monotonic() < deadline:
            if self.get_task(task_id).get("state") == "running":
                break
            time.sleep(self.args.poll_interval)
        else:
            raise TimeoutError("long task did not enter running state; refusing to cancel a finished task")
        status, payload = self.request("POST", f"/tasks/{quote(task_id, safe='')}/cancel")
        if status != 200 or payload.get("task", {}).get("state") != "canceled":
            raise AssertionError(f"cancel did not return canceled: {payload}")
        if future.done():
            future.result()
        task = self.get_task(task_id)
        if task.get("state") != "canceled":
            raise AssertionError(f"task state after cancellation was {task.get('state')!r}")
        events = self.get_events(task_id)
        canceled = [e for e in events if e.get("type") == "worker.canceled"]
        if not canceled or not canceled[-1].get("payload", {}).get("hard_kill"):
            raise AssertionError("worker.canceled event did not confirm hard process-tree termination")

    def scenario_expiry(self) -> None:
        task_id = self.task_id("expiry")
        future = self.start_task(task_id, self.args.approval_prompt)
        approval = self.pending_approval(task_id, time.monotonic() + self.args.scenario_timeout)
        expires_at = datetime.fromisoformat(approval["expires_at"].replace("Z", "+00:00"))
        remaining = max(0.0, (expires_at - datetime.now(timezone.utc)).total_seconds())
        if remaining > self.args.max_expiry_wait:
            cleanup_status, cleanup_payload = self.request(
                "POST", f"/approvals/{quote(approval['approval_id'], safe='')}",
                {"task_id": task_id, "approved": False},
            )
            cleanup_note = ""
            if cleanup_status != 200 or cleanup_payload.get("task", {}).get("state") != "canceled":
                cleanup_note = f"; failed to reject the test approval for cleanup: {cleanup_payload}"
            raise RuntimeError(
                f"approval expires in {remaining:.1f}s (limit {self.args.max_expiry_wait:.1f}s); "
                "set PAIMON_APPROVAL_EXPIRY_SECONDS in the realm env and restart the API"
                f"{cleanup_note}"
            )
        time.sleep(remaining + self.args.expiry_grace)
        status, payload = self.request("POST", f"/approvals/{quote(approval['approval_id'], safe='')}",
                                       {"task_id": task_id, "approved": True})
        if status != 200 or payload.get("task", {}).get("state") != "failed":
            raise AssertionError(f"expired approval was not rejected by resume: HTTP {status}, {payload}")
        if future.done():
            future.result()
        events = self.get_events(task_id)
        if any(e.get("type") == "approval.executed" for e in events):
            raise AssertionError("expired approval was consumed")
        if self.args.approvals_file:
            record_status = self.approval_record_status(approval["approval_id"])
            if record_status != "pending":
                hint = self._checked_file_hint(record_status)
                raise AssertionError(f"expired approval should remain pending; got {record_status!r}{hint}")
        # The expiry assertion is complete. Reject the now-expired request so
        # it does not remain as a misleading approval card in the PWA.
        cleanup_status, cleanup_payload = self.request(
            "POST", f"/approvals/{quote(approval['approval_id'], safe='')}",
            {"task_id": task_id, "approved": False},
        )
        if cleanup_status != 200 or cleanup_payload.get("task", {}).get("state") != "canceled":
            raise RuntimeError(f"could not reject expired test approval for cleanup: {cleanup_payload}")
        if self.args.approvals_file:
            record_status = self.approval_record_status(approval["approval_id"])
            if record_status != "rejected":
                hint = self._checked_file_hint(record_status)
                raise AssertionError(f"expired approval cleanup status was {record_status!r}, expected 'rejected'{hint}")

    def run(self) -> int:
        status, realm_info = self.request("GET", "/realm")
        if status != 200:
            raise RuntimeError(f"authenticated realm check failed with HTTP {status}")
        actual_realm = str(realm_info.get("realm", self.realm))
        if actual_realm != self.realm:
            raise RuntimeError(f"API realm is {actual_realm!r}, requested {self.realm!r}")
        scenarios = [
            ("Approval then resume", self.scenario_approval_resume),
            ("Rejection", self.scenario_rejection),
            ("Cancellation", self.scenario_cancellation),
            ("Approval expiry", self.scenario_expiry),
        ]
        for name, action in scenarios:
            try:
                detail = action()
                self.results.append(Result(name, "PASS", detail or "assertions satisfied"))
            except Exception as exc:  # keep running to report independent scenario outcomes
                self.results.append(Result(name, "FAIL", str(exc)))
        return 0 if all(result.status == "PASS" for result in self.results) else 1

    def close(self) -> None:
        self.client.close()
        self.pool.shutdown(wait=False, cancel_futures=True)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.getenv("PAIMON_API_BASE_URL"),
                        help="realm API origin or /api base (or PAIMON_API_BASE_URL)")
    parser.add_argument("--token", default=os.getenv("PAIMON_API_TOKEN"),
                        help="bearer token (or PAIMON_API_TOKEN); never printed")
    parser.add_argument("--realm", default=os.getenv("PAIMON_REALM", "personal"))
    parser.add_argument("--approval-prompt", default=os.getenv(
        "PAIMON_LIFECYCLE_APPROVAL_PROMPT",
        "Use the web_search tool to search for the exact phrase 'Paimon lifecycle check'. Then summarize the result.",
    ))
    parser.add_argument("--long-task-prompt", default=os.getenv(
        "PAIMON_LIFECYCLE_LONG_PROMPT",
        "Write a detailed, 5000-word explanation of how to plan a fictional garden, with many concrete sections.",
    ))
    parser.add_argument("--approvals-file", type=Path, default=os.getenv("PAIMON_APPROVALS_FILE"),
                        help="optional local approvals.json path for direct durable-record assertions")
    parser.add_argument("--llm-profile", default=os.getenv("PAIMON_LLM_PROFILE", "unspecified"))
    parser.add_argument("--model", default=os.getenv("LLM_MODEL", "unspecified"))
    parser.add_argument("--report", type=Path, default=Path("docs/handoffs/lifecycle-results.md"))
    parser.add_argument("--scenario-timeout", type=float, default=240)
    parser.add_argument("--start-timeout", type=float, default=90)
    parser.add_argument("--request-timeout", type=float, default=300)
    # Leave room for the PWA's own 5-second refresh under the local API's
    # per-client request limit while the task is waiting for approval.
    parser.add_argument("--poll-interval", type=float, default=10.0)
    parser.add_argument("--max-expiry-wait", type=float, default=120)
    parser.add_argument("--expiry-grace", type=float, default=2)
    args = parser.parse_args(argv)
    if not args.base_url:
        parser.error("--base-url or PAIMON_API_BASE_URL is required")
    if not args.token:
        parser.error("--token or PAIMON_API_TOKEN is required")
    if not args.realm.strip():
        parser.error("--realm cannot be empty")
    parsed = urlsplit(args.base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        parser.error("--base-url must be an http(s) URL")
    args.realm = args.realm.strip()
    if args.approvals_file is not None:
        args.approvals_file = Path(args.approvals_file)
    return args


def report(check: LifecycleCheck, exit_code: int) -> None:
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    safe_details = [r.detail.replace(check.args.token, "[redacted]").replace("|", "/") for r in check.results]
    table = "\n".join(
        f"| {result.name} | {result.status} | {('Issue: ' if result.status == 'FAIL' else '')}{detail} |"
        for result, detail in zip(check.results, safe_details)
    )
    block = (
        f"\n## Run {stamp}\n\n"
        f"- Realm: `{check.realm}`\n"
        f"- LLM profile: `{check.args.llm_profile}`\n"
        f"- Model: `{check.args.model}`\n"
        f"- Result: **{'PASS' if exit_code == 0 else 'FAIL'}**\n\n"
        "| Scenario | Result | Detail |\n|---|---|---|\n"
        f"{table}\n"
    )
    print(f"Realm: {check.realm} | LLM profile: {check.args.llm_profile} | Model: {check.args.model}")
    for result, detail in zip(check.results, safe_details):
        print(f"{result.status:4}  {result.name}: {detail}")
    report_path = check.args.report
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("a", encoding="utf-8") as stream:
        stream.write(block)
    print(f"Report appended to {report_path}")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    check = LifecycleCheck(args)
    try:
        try:
            exit_code = check.run()
        except Exception as exc:
            check.results.append(Result("API setup", "FAIL", str(exc)))
            exit_code = 1
        report(check, exit_code)
        return exit_code
    finally:
        check.close()


if __name__ == "__main__":
    raise SystemExit(main())
