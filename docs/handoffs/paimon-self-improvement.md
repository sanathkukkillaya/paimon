# Celestia/Paimon Implementation Handoff

Date: 2026-12-08
Branch: `celestia-dev`
Checkout: `D:\Sandbox\skukkillaya-paimon`
Single tracked handoff path: `docs/handoffs/paimon-self-improvement.md`

This file is intentionally retained at its original path for continuity, but it now covers the full reviewed Celestia/Paimon plan. Self-improvement is one phase of the plan, not the whole objective.

## Baseline

- Read `AGENTS.md`.
- Read council synthesis: `.agent-reviews/20261207-180817-721-eb89274653ef40b19586bd66696a1aae/final.md`.
- Read existing implementation docs before this update:
  - `docs/paimon-self-improvement-plan.md`
  - `docs/handoffs/paimon-self-improvement.md`
- The project baseline and Celestia slices are now committed on `celestia-dev`; do not reset, clean, overwrite, or discard future local work.
- Validation on `celestia-dev`: `.\venv\Scripts\python.exe -m unittest discover -s tests -v` ran 102 tests OK after slice 16.

Next validation command remains `python -m unittest discover -s tests -v`.

## Durable Plans

- Overall plan: `docs/celestia-plan.md`
- Self-improvement slice plan: `docs/paimon-self-improvement-plan.md`

The overall plan records the reviewed council decision:

- Paimon remains the main agent and default worker.
- Celestia starts as a staged package in this repo.
- Celestia owns policy, approvals, durable task/event state, realm isolation, audit controls, and worker adapter boundaries.
- Per-realm isolation is required for memory, tools, skills, credentials, data, endpoints, and audit stores.
- Phone access is PWA-first only after auth, TLS/private transport, audit, rate limits, and realm indicators.
- OpenJarvis is only an isolated challenger spike, not a dependency or runtime replacement.
- External claims and user-dependent deployment choices remain open/unverified.

## Completed Slice 1: Reviewed Durable Facts

Model-callable memory tools no longer directly mutate durable facts:

- `remember_fact` creates a pending `remember` proposal.
- `forget_fact` creates a pending `forget` proposal when the fact exists.
- Pending proposals are stored in `fact_proposals.json` beside existing memory files.
- Existing `facts.json` remains a plain list of strings.
- Human approval is available through console slash commands, not through a registered model tool.

Files changed for this slice:

- `core/memory.py`
- `tools/notes.py`
- `core/orchestrator.py`
- `paimon.py`
- `tests/test_orchestrator.py`
- `tests/test_skills.py`
- `docs/paimon-self-improvement-plan.md`

## Completed Slice 2: Local Policy Allowlist Foundation

Added the next small Celestia foundation milestone:

- New `celestia/` package with policy primitives independent of Paimon's tool registry.
- `celestia.policy.ToolPolicy` can preserve legacy all-tools behavior or enforce a fail-closed per-run allowlist.
- `ToolPolicy.visible_tools(...)` filters prompt-visible tools.
- `ToolPolicy.decide(...)` enforces dispatch allow/deny and carries a risk tier.
- `Orchestrator` now accepts `tool_policy` or `allowed_tools`.
- `respond(...)`, `execute_turn(...)`, and `handle(...)` can receive `allowed_tools`.
- `_system_prompt(...)` and `_run_tool(...)` use the same allowlist decision.

Files changed for this slice:

- `celestia/__init__.py`
- `celestia/policy.py`
- `core/orchestrator.py`
- `tests/test_orchestrator.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 3: Durable Approval Seam Skeleton

Added a local file-backed approval seam for Celestia-managed runs:

- New `celestia.approvals.FileApprovalStore` persists approval requests as JSON.
- Approval requests include id, tool, args, canonical args hash, risk, status, summary, and timestamps.
- Managed `Orchestrator` accepts `approval_store`.
- Approval-required tool calls create/reuse a pending approval request and return `WAITING_APPROVAL [...]` before execution.
- Read-only tool calls still execute when an approval store is present.
- Approval actions are still not registered as model-callable tools.

Files changed for this slice:

- `celestia/__init__.py`
- `celestia/approvals.py`
- `core/orchestrator.py`
- `tests/test_orchestrator.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 4: Trusted Approval Decisions and Exact Resume

Added trusted host-only approval decisions and exact-call execution:

- `FileApprovalStore.approve(...)` and `reject(...)` mark pending requests approved or rejected.
- `FileApprovalStore.consume_approved(...)` verifies request id, tool name, and args hash, then marks an approved request executed before tool execution.
- `Orchestrator.execute_approved_tool(...)` is a host-callable Python method, not a model tool.
- Approved exact calls can execute once.
- Rejected, mismatched, missing, or already-executed approvals do not execute.
- Tests were added for approve, reject, hash mismatch, duplicate pending reuse, one-time execution, and non-model-callable approvals.

Files changed for this slice:

- `celestia/__init__.py`
- `celestia/approvals.py`
- `core/orchestrator.py`
- `tests/test_orchestrator.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 5: Minimal Task/Event Ledger

Added a Celestia-local task/event ledger:

- New `celestia.ledger.FileLedger` stores tasks and append-only events as JSON.
- Tasks include id, title, realm, state, timestamps, and optional client idempotency key.
- Events include id, task id, type, payload, timestamp, and per-task sequence.
- Creating a task records an initial `task.created` event.
- State changes record `task.state_changed` events.
- Client keys are idempotent per realm.
- Tests cover task creation, idempotency, append order, state updates, unknown task rejection, and realm filtering.

Files changed for this slice:

- `celestia/__init__.py`
- `celestia/ledger.py`
- `tests/test_ledger.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 6: Approval Records Linked to Task Events

Approval records can now be attached to ledger tasks:

- `ApprovalRequest` has optional `task_id`.
- `FileApprovalStore.create_pending(..., task_id=...)` stores task context.
- If a ledger is attached, approval requests validate task existence.
- Approval lifecycle events are appended to the task ledger:
  - `approval.requested`
  - `approval.approved`
  - `approval.rejected`
  - `approval.executed`
- Approval requests move the task to `waiting_approval` with a state-change event.
- Managed `Orchestrator.respond(...)`, `execute_turn(...)`, and `handle(...)` accept `task_id`.
- Tests cover task-linked approval request, approval/rejection events, and execution events.

Files changed for this slice:

- `celestia/approvals.py`
- `core/orchestrator.py`
- `tests/test_orchestrator.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 7: Worker Adapter Contract Skeleton

Added the protocol-neutral Celestia worker boundary:

- New `celestia.worker` module defines plain dataclasses for worker capabilities, requests, events, results, and approval resumes.
- New `WorkerAdapter` protocol defines submit, status, events, cancel, and approval-resume methods.
- Worker state constants are shared from Celestia without importing Paimon runtime registries.
- Tests use a fake worker to validate submit/status/events/cancel/approval-resume semantics.
- No concrete subprocess worker, API, or runtime routing was added in this slice.

Files changed for this slice:

- `celestia/__init__.py`
- `celestia/worker.py`
- `tests/test_worker.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 8: Realm Configuration Validation Foundation

Added host-side realm safety validation without changing Paimon's runtime entry points:

- New `celestia.realm` module defines plain `RealmConfig` data and `RealmValidationError`.
- Personal defaults validate as local-only safe.
- Office realm rejects unrestricted app launching.
- Realm sets must use separate env files, data directories, and skills directories.
- Non-PWA APIs must bind to loopback.
- PWA mode requires token auth and private transport/TLS readiness.

Files changed for this slice:

- `celestia/__init__.py`
- `celestia/realm.py`
- `tests/test_realm.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 9: Minimal In-Process Paimon Worker Adapter

Added the first concrete Paimon worker boundary while leaving existing entry points unchanged:

- New `core.worker_adapter.PaimonWorkerAdapter` implements the Celestia worker contract from the Paimon side.
- Worker requests create or reuse ledger tasks, then run `Orchestrator.execute_turn(...)` with allowed tools and task id.
- Task-linked approval requests surface as `waiting_approval` worker results without executing approval-required tools.
- Adapter exposes status, events, cancel, and approval-resume rejection handling.
- `FileLedger.create_task(...)` can now accept a trusted explicit task id for managed worker requests.
- No subprocess management, tray/wake routing, API, or PWA behavior was added in this slice.

Files changed for this slice:

- `celestia/ledger.py`
- `core/worker_adapter.py`
- `tests/test_paimon_worker_adapter.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 10: Opt-In Managed Worker Factory

Added explicit construction for managed local Paimon workers:

- New `core.managed_worker.build_managed_worker(...)` wires memory, ledger, approval store, orchestrator, and `PaimonWorkerAdapter`.
- Construction requires explicit memory, ledger, and approvals paths.
- The approval store and ledger share the same task context.
- Default allowed tools can be supplied once and flow into worker submissions.
- Realm config is validated before construction.
- Existing console, tray, wake-word, and chat entry points are unchanged.

Files changed for this slice:

- `core/managed_worker.py`
- `tests/test_managed_worker.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 11: Token-Auth Local API Router

Added a framework-free local API foundation without starting any listener:

- New `core.local_api.LocalPaimonApi` routes requests around a supplied managed worker.
- All routes require `Authorization: Bearer <token>`.
- `POST /tasks` submits a managed worker request.
- `GET /tasks/{task_id}` returns worker status.
- `GET /tasks/{task_id}/events` returns task events.
- `POST /approvals/{approval_id}` resumes an approval decision through the host-side worker adapter.
- No HTTP server startup, remote binding, PWA, TLS, or phone exposure was added.

Files changed for this slice:

- `core/local_api.py`
- `tests/test_local_api.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 12: Opt-In Loopback HTTP Wrapper

Added a standard-library HTTP wrapper without default startup:

- New `core.local_server.validate_loopback_bind(...)` rejects non-loopback bind hosts.
- New `core.local_server.dispatch_http(...)` dispatches HTTP-shaped requests to `LocalPaimonApi` without opening a socket.
- New `core.local_server.make_handler(...)` adapts the API to `BaseHTTPRequestHandler`.
- New `core.local_server.create_local_server(...)` constructs a `ThreadingHTTPServer` only when explicitly called.
- Tests avoid long-running sockets and validate the safe dispatch seam.

Files changed for this slice:

- `core/local_server.py`
- `tests/test_local_server.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 13: Opt-In Realm Host Config Builder

Added explicit realm host construction helpers:

- New `core.realm_launcher.build_realm_host_config(...)` derives `.env.<realm>`, data, skills, ledger, and approvals paths for a realm.
- New `validate_realm_hosts(...)` checks realm path separation across host configs.
- New `build_managed_realm_worker(...)` constructs a managed worker from the realm host config.
- New `build_local_realm_api(...)` constructs a token-auth local API from the realm host config.
- The slice does not mutate process environment, load per-realm env files, start servers, or alter default entry points.

Files changed for this slice:

- `core/realm_launcher.py`
- `tests/test_realm_launcher.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 14: Console Progress Visibility for Long Turns

Reduced blind-box behavior during tool-using turns:

- `Orchestrator` now emits `thinking...` status callbacks before model calls.
- Tool completion now emits `<tool> finished; summarizing result...`.
- `daily_briefing` has a specific status message: `building your daily briefing...`.
- Console chat now prints heartbeat lines every 5 seconds during silent waits, including elapsed time and the current status.
- The heartbeat tells the creator that `Ctrl+C` can interrupt the turn.
- Tests cover status callback ordering and the daily briefing status string.

Files changed for this slice:

- `core/orchestrator.py`
- `paimon.py`
- `tests/test_orchestrator.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 15: Interruptible Console Turns and Direct Briefing

Fixed the remaining daily-briefing blind-box failure:

- Console chat turns now run the model/orchestrator call in a daemon worker thread.
- The main console thread owns heartbeat and can respond to `Ctrl+C` while a backend call is still blocked.
- `Ctrl+C` now stops waiting for that turn instead of waiting for the backend call to return.
- Added `/briefing`, `/daily`, and `/daily_briefing` console commands.
- Natural requests such as "Give me my daily briefing" now run the briefing tool directly instead of waiting for the model to decide to call it.
- Added tests for direct daily-briefing request detection.

Files changed for this slice:

- `paimon.py`
- `tests/test_console_ux.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Completed Slice 16: Reasoning-Model Compatibility Hardening

Fixed the silent-response failure seen with reasoning-capable local models:

- `LLMManager.get_response(...)` now treats empty final content as a backend compatibility failure.
- Empty responses are retried once with `reasoning_effort="none"` and OpenAI-compatible `extra_body={"think": False}` hints.
- Optional compatibility fields are dropped if a backend rejects them with `BadRequestError`.
- If the retry is still empty, PAIMON returns a visible `Error:` explaining that the backend produced no user-visible answer instead of silently returning blank text.
- `stream_response(...)` now falls back to the same non-stream compatibility retry if a stream ends without any visible content.
- Tests cover non-stream retry, stream fallback, and the still-empty visible-error path.
- Live configured LLM smoke check returned `PAIMON configured works`.

Files changed for this slice:

- `core/llm.py`
- `tests/test_llm.py`
- `docs/celestia-plan.md`
- `docs/handoffs/paimon-self-improvement.md`

## Decisions

- Approval is intentionally not exposed through `tools.REGISTRY`.
- Console slash commands remain the current human-only fact review surface.
- Direct `Memory.add_fact` and `Memory.forget_fact` remain available for trusted host/user actions and compatibility.
- Per-run allowlisting defaults to legacy behavior unless a managed caller supplies an allowlist.
- Durable approval enforcement activates only when a managed caller supplies an approval store; default Paimon remains compatible for now.
- Approved calls are consumed before execution to prevent replay if the process dies after the tool starts.
- Proposed skill changes remain inert and out of the active loader directory.
- Safe local-only defaults are chosen where product/deployment choices are unresolved.
- Worker adapter objects are protocol-neutral data first; concrete Paimon subprocess behavior stays outside Celestia core.
- Realm validation is host-side and inert until a managed launcher supplies realm configs.
- The first Paimon worker adapter is intentionally in-process to prove the contract before adding subprocess lifecycle complexity.
- Managed worker construction is explicit and opt-in; legacy entry points still use their existing defaults.
- The first API slice is a token-auth router only; server startup and phone exposure remain separate gated decisions.
- The HTTP wrapper is also opt-in; default Paimon entry points do not start a server.
- Realm host construction derives paths but does not mutate process environment; pre-import env/skills overrides remain a later launcher/subprocess concern.
- Default console UX should show progress and heartbeat during long model/tool waits instead of appearing frozen.
- Common built-in deterministic workflows, starting with daily briefing, should not require an LLM round trip merely to choose the obvious tool.
- Reasoning-capable models are supported at the provider boundary; PAIMON should not require users to hand-tune `.env` just to avoid blank reasoning-only replies.

## Risks and Gaps

- Validation after slice 16 passed: 102 tests OK.
- Configured LLM smoke check passed with `PAIMON configured works`.
- Tray/chat UI has no proposal review controls yet.
- Tray/chat now receives the same status callbacks, but it does not yet have a timed heartbeat like the console.
- If a backend call is abandoned with `Ctrl+C`, the daemon request may still finish in the background; a future subprocess worker can provide hard cancellation.
- Durable approval records, exact-call resume, task ledger, and approval task events exist.
- A file-backed task/event ledger exists; no SQLite store yet.
- A protocol-neutral worker adapter contract and minimal in-process Paimon adapter exist; no concrete Paimon subprocess worker exists yet.
- Realm config validation and path-building host config exist; no subprocess launcher or pre-import env/skills override wiring exists yet.
- An opt-in managed worker factory, token-auth local API router, and loopback HTTP wrapper exist; no default server startup, PWA, or phone transport exists yet.
- Existing tray and wake-word paths still call `execute_turn` without a managed allowlist.
- Risk tiers force approval only in managed runs with an approval store.
- External products/protocols remain unverified.

## Next Exact Milestone for OpenCode

Add the next safe subprocess-launcher foundation:

1. Add an opt-in subprocess launcher plan or module that can prepare per-realm environment variables before importing Paimon runtime modules.
2. Keep it dry-run/testable first; do not make default console/tray/wake paths use it yet.
3. Ensure skills directory, data directory, and env file choices remain per-realm.
4. Add tests around generated environment, command arguments, and unsafe config rejection without starting a long-running worker.
5. Run `python -m unittest discover -s tests -v`.

## OpenCode Continuation Prompt

Continue in `D:\Sandbox\skukkillaya-paimon` on branch `celestia-dev`. Read `AGENTS.md`, `docs/celestia-plan.md`, and this handoff. Preserve unrelated work; do not reset or clean. Treat the completed fact-proposal, per-run allowlist, file-backed approval seam, trusted exact-call resume, file-backed ledger, task-linked approvals, worker adapter contract, realm config validation, minimal in-process Paimon worker adapter, opt-in managed worker factory, token-auth local API router, opt-in loopback HTTP wrapper, opt-in realm host config builder, console progress/interruptibility, direct briefing path, and reasoning-model compatibility hardening as validated existing work. Implement a dry-run subprocess launcher foundation next, with tests and handoff update.
