# Managed worker lifecycle check

`scripts/lifecycle_check.py` drives the realm's authenticated local API. Set
`PAIMON_API_BASE_URL` and `PAIMON_API_TOKEN` in the environment, then run:

```powershell
.\venv\Scripts\python.exe scripts\lifecycle_check.py --realm personal --llm-profile unspecified --model gemma4:latest
```

Use `--approval-prompt` when the configured model needs a different wording to
select an approval-required tool. `--long-task-prompt` can tune the cancellation
scenario. The runner checks one-time consumption through the API's
`approval.executed` and `worker.approved_tool_result` events. Pass
`--approvals-file <path>` to also assert the durable record status directly.
Tokens are read from arguments or environment, never included in the report.

Approval expiry defaults to 15 minutes. For a quick expiry scenario, set
`PAIMON_APPROVAL_EXPIRY_SECONDS=10` in that realm's env file and restart its API
before running. The runner reads the actual `expires_at` returned by the API,
waits through it, then confirms approval fails and no execution event exists.
`--max-expiry-wait` limits how long it will wait; an over-limit expiry is
reported as a failure with setup guidance.

## Manual crash safety scenarios

The public API does not expose a worker PID or a pause point between approval
consumption and result recording. These two checks therefore require a manual
process interruption. Use a disposable task and the exact realm's worker PID;
do not kill the API host or another realm's child process.

1. **Pending approval survives restart:** start a task with the configured
   approval prompt and wait for `/api/tasks/{task_id}` to show
   `waiting_approval`. The submit child has exited by this point. Stop and
   restart that realm's API host. Assert the task is still `waiting_approval`,
   the matching approval is still listed by `GET /api/approvals`, and it can
   still be approved if its `expires_at` is in the future. If expired, approval
   must fail.
2. **Consumed approval is never retried:** approve a disposable pending task.
   During the resume request, watch its ledger for `approval.executed`, then
   terminate that task's `--celestia-worker` child before
   `worker.approved_tool_result` is appended. Restart the realm API host and
   submit the same approval resume once more. Assert the task becomes
   `needs_attention`, its approval record remains `executed`, and no second
   `approval.executed` or tool result event appears. The API has no public
   endpoint for durable approval records, so use the realm's local
   `approvals.json` for the record-status assertion.

## Results

Runs append timestamped per-scenario results below. Failures are recorded as
issues and should be investigated before changing runtime behavior.

## Execution attempt — 2026-12-13 21:23 Asia/Calcutta

The configured personal and office realms both have PWA/token auth enabled and
use port `8765`; neither had a listener on that port. The project venv launcher
could not start because its Python 3.14 target returned `Access is denied`, and
no alternate Python launcher was available. No lifecycle scenario was
submitted, so these are environment issues rather than scenario failures.

| Realm | LLM profile | Model | Result | Issue |
|---|---|---|---|---|
| personal | unspecified | `gemma4:latest` | NOT RUN | API listener unavailable; Python runtime could not start. |
| office | unspecified | `gemma4:12b` | NOT RUN | API listener unavailable; Python runtime could not start. |

The approval, rejection, cancellation, expiry, and crash-safety scenarios
remain unobserved in this attempt. The crash-safety steps above are manual and
were not performed.
