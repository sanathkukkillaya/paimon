# Celestia/Paimon Implementation Plan

Status: durable local plan derived from council review. This is the source plan for implementation in this repo.

External products, protocol support, compatibility claims, costs, terms, telemetry behavior, and hosted-service controllability are unverified until checked against pinned upstream sources. User-dependent deployment choices are documented as open decisions, not assumed facts.

## Architecture Decision

- Paimon remains the main conversational agent and default worker.
- Celestia starts as a staged package in this repository, then extracts only if deployment or reuse pressure justifies it.
- Celestia owns policy, approvals, durable task/event state, realm isolation, audit controls, and worker adapters.
- Paimon remains usable through existing console, voice, tray, chat, wake-word, and `paimon.pyw` entry points during the transition.
- OpenJarvis is not a dependency or replacement. It may be evaluated only as an isolated challenger spike with synthetic/redacted data and a pre-written benchmark.

## Invariants

- Policy, permissions, credential rules, sandbox rules, realm isolation, approvals, and audit controls are trusted host behavior, not model-learned behavior.
- Secrets are never placed in prompts, model-visible arguments, proposal text, task/event rows, or logs.
- Candidate skills remain inert text outside the active loader directory until explicitly reviewed, installed, and validated.
- Durable learning is proposal-based: models may propose facts, skills, prompts, routing rules, benchmarks, or worker changes; trusted code applies approved changes.
- Regression evaluation and rollback planning precede activation of any durable behavior change.
- Ambiguous realm routing fails safe and asks the creator instead of guessing.

## Staged Implementation

### Stage 0: Local Policy Foundation

- Add a `celestia/` package with no dependency on Paimon's process-global registries.
- Add per-run tool allowlists that filter both prompt-visible tools and dispatch.
- Add risk labels for read-only, reversible-local, and approval-required tool classes.
- Preserve default Paimon behavior unless a managed caller supplies a policy.
- Keep validation offline: `python -m unittest discover -s tests -v`.

### Stage 1: Reviewed Durable Facts and Learning Proposals

- Replace model-direct durable fact writes with pending fact proposals.
- Keep `facts.json` backward-compatible as a plain list of approved fact strings.
- Store fact proposals separately and expose human-only approval/rejection actions.
- Keep skill proposals inert; do not generate or execute Python skill files in this stage.
- Add proposal tests and no-model-approval-tool tests.

### Stage 2: Durable Approval Seam

- Persist pending approvals before execution with exact tool name, arguments hash, readable summary, risk tier, expiry, and task context.
- Stop the worker at `WAITING_APPROVAL` without executing approval-required actions.
- On approval, re-check policy and argument hash, execute exactly once, record the result, and continue.
- If process death may have occurred after execution but before recording, mark the task `NEEDS_ATTENTION`; do not blind retry.

### Stage 3: Celestia Ledger and Worker Adapter

- Add local durable storage for tasks, append-only events, and approvals; JSON-backed storage is the current foundation, with SQLite still planned before higher-concurrency use.
- Introduce a protocol-neutral worker adapter contract: capabilities, submit, status/events, cancel, approval suspend/resume, artifacts/result, idempotency key, lease/heartbeat, and timeout.
- Run Paimon as a worker subprocess through the adapter for managed tasks.
- Keep Celestia core independent of Paimon imports; put Paimon-specific adapter code at the boundary.

### Stage 4: Per-Realm Isolation

- Run one process and one data directory per realm.
- Keep personal and office memory, tools, skills, data, credentials, LLM endpoints, env files, and audit stores separate.
- Add pre-import env-file and skills-dir overrides before `core.config` and `core.skills` load.
- Validate realm config at startup and fail closed for unsafe combinations, such as office realm with unrestricted app launching.
- No shared DB or cross-realm hub in MVP.

### Stage 5: Local API and PWA-First Phone Access

- Add loopback-only API first, with local token auth.
- Add PWA access only after authentication, TLS/private transport, rate limits, audit logging, and realm indicators exist.
- Default phone topology is separate origin/credential per realm node.
- Messengers, if ever used, are personal-realm content-free notifications only; no approvals, secrets, or sensitive payloads.

### Stage 6: Optional External Workers and Challenger Spikes

- Verify external protocols and products before relying on them.
- Evaluate OpenJarvis only in an isolated environment with synthetic/redacted data, dummy credentials, egress logging, telemetry review, canary-secret checks, prompt-injection checks, and clean rollback.
- Adopt a challenger only as a scoped worker after it beats Paimon on a pre-registered benchmark and passes security gates.

## Current Implementation State

- Slice 1 complete in code: model-called `remember_fact` and `forget_fact` create review proposals instead of directly mutating durable facts.
- Slice 2 complete in code: local `celestia.policy.ToolPolicy` scaffolding exists, and `Orchestrator` can enforce per-run tool allowlists in prompt exposure and dispatch.
- Slice 3 complete in code: local `celestia.approvals.FileApprovalStore` can persist approval-required tool calls, and managed `Orchestrator` runs stop before executing those tools.
- Slice 4 complete in code: `FileApprovalStore` has trusted host-only approve/reject/consume methods, and `Orchestrator.execute_approved_tool(...)` can execute an approved exact call once.
- Slice 5 complete in code: `celestia.ledger.FileLedger` provides local tasks and append-only events.
- Slice 6 complete in code: approval records can carry task ids, and approval lifecycle actions append ledger events.
- Slice 7 complete in code: `celestia.worker` defines the protocol-neutral worker adapter contract and plain request/result/event dataclasses.
- Slice 8 complete in code: `celestia.realm` validates realm config, rejects unsafe office app launching, enforces separated env/data/skills paths across realms, and keeps non-PWA API binding loopback-only.
- Slice 9 complete in code: `core.worker_adapter.PaimonWorkerAdapter` implements a minimal in-process Paimon worker boundary with ledger task creation/use, allowed-tool forwarding, task-linked approvals, status/events, cancel, and approval rejection handling.
- Slice 10 complete in code: `core.managed_worker.build_managed_worker(...)` creates an opt-in managed local worker from explicit memory, ledger, approvals, realm, and tool-policy inputs.
- Slice 11 complete in code: `core.local_api.LocalPaimonApi` provides a framework-free bearer-token request router for task submit/status/events and approval decisions around a supplied managed worker.
- Slice 12 complete in code: `core.local_server` provides an opt-in loopback-only HTTP wrapper around `LocalPaimonApi`, with bind-host validation and socket-free dispatch tests.
- Slice 13 complete in code: `core.realm_launcher` derives per-realm env/data/skills/ledger/approval paths and constructs managed realm workers/APIs without mutating process environment.
- Slice 14 complete in code: console/orchestrator progress visibility now reports thinking, tool-specific work, tool completion/summarization, and console heartbeat messages during silent waits.
- Slice 15 complete in code: console turns now run in an interruptible worker/main-thread wait pattern, and daily briefing requests use a direct deterministic briefing path instead of waiting for the model to choose the tool.
- Slice 16 complete in code: `LLMManager` now retries empty reasoning-only responses with reasoning disabled hints and surfaces a visible error instead of returning silent blank text.
- No default HTTP server startup, subprocess Paimon worker, process env override launcher, or PWA exists yet.
- Validation after slice 16 passed on `celestia-dev`: 102 tests OK.

## Open Decisions

- Always-on host topology and whether office runs on a separate OS user, machine, or VM.
- Office egress policy and approved LLM endpoints.
- Local API stack and authentication/pairing mechanism.
- TLS termination or private-overlay approach for phone access.
- Windows sandbox technology for code-executing workers.
- Credential store choice.
- Retention, redaction, backup cadence, and restore-test schedule.
- Whether to authorize any OpenJarvis spike, and under which timebox.
