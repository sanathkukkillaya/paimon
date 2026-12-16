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

For the approval/resume scenario, a PASS confirms that the approved call was
consumed once and its result was recorded. If the model asks for another tool
approval after receiving that result, the run records PASS with a note and
rejects the separate follow-up request so it does not leave a test approval
card behind. Tool result text (including an empty or unavailable web-search
result) is not judged for content by this lifecycle check. Polling defaults to
10 seconds to leave room for the PWA's 5-second refresh under the local API
request limit; `--poll-interval` can tune this for a quieter client
environment.

Approval expiry defaults to 15 minutes. For a quick expiry scenario, set
`PAIMON_APPROVAL_EXPIRY_SECONDS=10` in that realm's env file and restart its API
before running. The runner reads the actual `expires_at` returned by the API,
waits through it, then confirms approval fails and no execution event exists.
`--max-expiry-wait` limits how long it will wait; an over-limit expiry is
reported as a failure with setup guidance. The test request is rejected for
cleanup when the configured expiry exceeds the wait limit, and an expired
request is rejected after the expiry assertion succeeds, so test approvals do
not remain in the PWA queue.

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

## Run 2026-12-16T16:41:53+05:30

- Realm: `personal`
- LLM profile: `your profile name`
- Model: `your model name`
- Result: **FAIL**

| Scenario | Result | Detail |
|---|---|---|
| API setup | FAIL | Issue: API realm is 'office', requested 'personal' |

## Run 2026-12-16T16:43:20+05:30

- Realm: `office`
- LLM profile: `your profile name`
- Model: `your model name`
- Result: **FAIL**

| Scenario | Result | Detail |
|---|---|---|
| Approval then resume | FAIL | Issue: task did not enter waiting_approval |
| Rejection | FAIL | Issue: GET /tasks/lc-1797419574-f5c4d5a5-reject returned HTTP 429: rate limit exceeded |
| Cancellation | FAIL | Issue: GET /tasks/lc-1797419574-f5c4d5a5-cancel returned HTTP 429: rate limit exceeded |
| Approval expiry | FAIL | Issue: GET /approvals returned HTTP 429: rate limit exceeded |

## Run 2026-12-16T16:48:18+05:30

- Realm: `office`
- LLM profile: `Ollama office`
- Model: `gemma4:12b`
- Result: **FAIL**

| Scenario | Result | Detail |
|---|---|---|
| Approval then resume | FAIL | Issue: task did not enter waiting_approval |
| Rejection | FAIL | Issue: GET /tasks/lc-1797419871-b549f183-reject returned HTTP 429: rate limit exceeded |
| Cancellation | FAIL | Issue: GET /tasks/lc-1797419871-b549f183-cancel returned HTTP 429: rate limit exceeded |
| Approval expiry | FAIL | Issue: GET /approvals returned HTTP 429: rate limit exceeded |

## Run 2026-12-16T16:58:35+05:30

- Realm: `office`
- LLM profile: `Ollama office`
- Model: `gemma4:12b`
- Result: **FAIL**

| Scenario | Result | Detail |
|---|---|---|
| Approval then resume | FAIL | Issue: GET /approvals returned HTTP 429: rate limit exceeded |
| Rejection | FAIL | Issue: GET /approvals returned HTTP 429: rate limit exceeded |
| Cancellation | FAIL | Issue: GET /tasks/lc-1797420487-c561add4-cancel returned HTTP 429: rate limit exceeded |
| Approval expiry | FAIL | Issue: GET /approvals returned HTTP 429: rate limit exceeded |

## Run 2026-12-16T17:10:41+05:30

- Realm: `office`
- LLM profile: `Ollama office`
- Model: `gemma4:12b`
- Result: **FAIL**

| Scenario | Result | Detail |
|---|---|---|
| Approval then resume | FAIL | Issue: task did not enter waiting_approval |
| Rejection | FAIL | Issue: task reached canceled before requesting approval |
| Cancellation | PASS | assertions satisfied |
| Approval expiry | FAIL | Issue: task reached canceled before requesting approval |

## Run 2026-12-16T17:17:56+05:30

- Realm: `office`
- LLM profile: `Ollama office`
- Model: `gemma4:12b`
- Result: **FAIL**

| Scenario | Result | Detail |
|---|---|---|
| Approval then resume | FAIL | Issue: task did not enter waiting_approval |
| Rejection | FAIL | Issue: approval record status was None, expected 'rejected' |
| Cancellation | PASS | assertions satisfied |
| Approval expiry | FAIL | Issue: approval expires in 896.0s (limit 120.0s); set PAIMON_APPROVAL_EXPIRY_SECONDS in the realm env and restart the API |

## Run 2026-12-16T17:37:42+05:30

- Realm: `office`
- LLM profile: `Ollama office`
- Model: `gemma4:12b`
- Result: **FAIL**

| Scenario | Result | Detail |
|---|---|---|
| Approval then resume | FAIL | Issue: expected exactly one approval execution for the task and it to be 7b25201cbca1; got 0 |
| Rejection | FAIL | Issue: approval record status was None, expected 'rejected' |
| Cancellation | PASS | assertions satisfied |
| Approval expiry | FAIL | Issue: expired approval should remain pending; got None |

## Run 2026-12-16T22:44:06+05:30

- Realm: `office`
- LLM profile: `Ollama office`
- Model: `gemma4:12b`
- Result: **FAIL**

| Scenario | Result | Detail |
|---|---|---|
| Approval then resume | PASS | approved tool executed exactly once; task completed |
| Rejection | PASS | assertions satisfied |
| Cancellation | FAIL | Issue: GET /tasks/lc-1797441099-12ae8426-cancel/events returned HTTP 429: rate limit exceeded |
| Approval expiry | FAIL | Issue: GET /approvals returned HTTP 429: rate limit exceeded |

## Run 2026-12-16T22:44:23+05:30

- Realm: `office`
- LLM profile: `Ollama office`
- Model: `gemma4:12b`
- Result: **FAIL**

| Scenario | Result | Detail |
|---|---|---|
| Approval then resume | FAIL | Issue: GET /approvals returned HTTP 429: rate limit exceeded |
| Rejection | FAIL | Issue: GET /approvals returned HTTP 429: rate limit exceeded |
| Cancellation | FAIL | Issue: GET /tasks/lc-1797441261-9d923f4b-cancel returned HTTP 429: rate limit exceeded |
| Approval expiry | FAIL | Issue: GET /approvals returned HTTP 429: rate limit exceeded |

## Run 2026-12-16T22:53:00+05:30

- Realm: `office`
- LLM profile: `Ollama office`
- Model: `gemma4:12b`
- Result: **PASS**

| Scenario | Result | Detail |
|---|---|---|
| Approval then resume | PASS | approved tool executed exactly once; task completed |
| Rejection | PASS | assertions satisfied |
| Cancellation | PASS | assertions satisfied |
| Approval expiry | PASS | assertions satisfied |
