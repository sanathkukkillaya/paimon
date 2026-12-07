# Celestia/Paimon Implementation Handoff

Date: 2026-12-07
Branch: `main`
Checkout: `D:\Sandbox\skukkillaya-paimon`
Single tracked handoff path: `docs/handoffs/paimon-self-improvement.md`

This file is intentionally retained at its original path for continuity, but it now covers the full reviewed Celestia/Paimon plan. Self-improvement is one phase of the plan, not the whole objective.

## Baseline

- Read `AGENTS.md`.
- Read council synthesis: `.agent-reviews/20261207-180817-721-eb89274653ef40b19586bd66696a1aae/final.md`.
- Read existing implementation docs before this update:
  - `docs/paimon-self-improvement-plan.md`
  - `docs/handoffs/paimon-self-improvement.md`
- Current `git status --short` still shows `README.md` modified and most project files untracked. Do not reset, clean, overwrite, or discard existing work.
- `README.md` was already modified before this work and was not edited here.
- Validation on `celestia-dev`: `python -m unittest discover -s tests -v` ran 65 tests OK after slice 6.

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

## Decisions

- Approval is intentionally not exposed through `tools.REGISTRY`.
- Console slash commands remain the current human-only fact review surface.
- Direct `Memory.add_fact` and `Memory.forget_fact` remain available for trusted host/user actions and compatibility.
- Per-run allowlisting defaults to legacy behavior unless a managed caller supplies an allowlist.
- Durable approval enforcement activates only when a managed caller supplies an approval store; default Paimon remains compatible for now.
- Approved calls are consumed before execution to prevent replay if the process dies after the tool starts.
- Proposed skill changes remain inert and out of the active loader directory.
- Safe local-only defaults are chosen where product/deployment choices are unresolved.

## Risks and Gaps

- Validation after slice 6 passed: 65 tests OK.
- Tray/chat UI has no proposal review controls yet.
- Durable approval records, exact-call resume, task ledger, and approval task events exist.
- A file-backed task/event ledger exists; no SQLite store yet.
- No Celestia API, worker adapter, realm launcher, PWA, or phone auth exists yet.
- Existing tray and wake-word paths still call `execute_turn` without a managed allowlist.
- Risk tiers force approval only in managed runs with an approval store.
- External products/protocols remain unverified.

## Next Exact Milestone for OpenCode

Define the worker adapter boundary without building the full platform:

1. Add `celestia.worker` with protocol/base dataclasses for capabilities, submit result, events/status, cancel, and approval resume inputs.
2. Keep the module independent of Paimon registries and runtime.
3. Add a lightweight Paimon adapter skeleton only if it does not change current entry-point behavior.
4. Add tests for contract objects and a fake worker implementation.
5. Run `python -m unittest discover -s tests -v`.

## OpenCode Continuation Prompt

Continue in `D:\Sandbox\skukkillaya-paimon` on branch `celestia-dev`. Read `AGENTS.md`, `docs/celestia-plan.md`, and this handoff. Preserve unrelated work; do not reset or clean. Treat the completed fact-proposal, per-run allowlist, file-backed approval seam, trusted exact-call resume, file-backed ledger, and task-linked approvals as validated existing work. Implement only the worker adapter contract skeleton next, with tests and handoff update.
