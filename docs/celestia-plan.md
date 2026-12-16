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

- Keep the API loopback-only with per-realm bearer authentication.
- Serve a same-origin installable PWA only when the realm explicitly enables it and uses token authentication.
- Apply request rate limits and write metadata-only API audit records to that realm's audit path.
- Keep phone requests on a private TLS reverse proxy/overlay that forwards to loopback; the built-in server does not provide TLS or bind to LAN interfaces.
- Default phone topology is separate origin/credential per realm node.
- Store the bearer token in session storage by default, with an explicit optional 14-day browser-local remember setting; never cache API responses in the service worker.
- Provide a realm identity banner, links-only origin switcher, per-realm app identity, and optional 14-day remembered token. Show any realm notice before task submission.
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
- Slice 17 implemented: an opt-in per-realm subprocess worker loads realm dotenv/data/skills paths before runtime initialization, runs task and approval-resume operations in dedicated processes, and supports process-tree hard cancellation. A subprocess-backed realm API factory and task-cancel route are available; default entry points remain unchanged.
- PWA and loopback HTTP startup are opt-in through `pwa_server.py`; no default server startup or non-loopback API bind is configured. User-confirmed phone access uses Cloudflare quick tunnels, with the Paimon bearer token as the only access gate; Cloudflare Access is not configured.
- Realm identity metadata and notices are validated per realm; the authenticated realm API reports identity, links, and the pre-submit notice. Manifest and icon assets are rendered per realm.
- The PWA shows the active realm, navigates to linked realm origins without cross-origin requests, and optionally remembers a token in browser local storage for 14 days from when the option is selected. Reconnects do not extend the expiry. A 401 or Lock clears both token stores.
- Validation after slice 16 passed on `celestia-dev`: 102 tests OK.
- Slice 17 local validation passed on `celestia-dev`: 122-test offline suite; actual temporary-realm child task; actual process-tree cancellation; approval suspension/resume and cancellation unit checks. Full LLM-backed lifecycle checks remain user-dependent. The earlier venv launcher `Access is denied` issue is not reproducible in this checkout.
- Slice 18 implemented: the loopback server can serve the mobile PWA for explicitly opted-in realms; the API exposes realm identity, task listing, and pending approvals. The server applies per-peer request limits, body-size limits, security headers, and metadata-only audit logging.
- Slice 18 local validation passed: 122-test Python suite; Node syntax checks; PWA manifest JSON; `git diff --check`. Browser-on-phone install/login/task/approval/cancel verification remains pending private transport and device setup.
- Slice 19 implemented: desktop tray chat opens the same PWA task/approval UI; voice and wake-word submissions use its per-realm CLI worker. `paimon.pyw` selects personal realm settings when `.env.personal` exists.
- Managed daily briefings use the deterministic read-only workflow without an LLM tool-selection turn, subject to the realm tool allowlist. Approval resume now reports `running` while the child completes, and the PWA automatically opens completed results.
- Slice 19 local validation passed: shared desktop/PWA wiring, wake-word command result forwarding, approval resume, result/error display, cancellation, and daily-briefing checks are covered by the 122-test suite plus PWA JavaScript syntax checks. Real LLM and phone verification remain separate.

### Celestia Follow-Up Hardening

- Durable approvals persist `expires_at` (15-minute default for newly created requests); expired pending or approved calls cannot proceed. Legacy records without expiry remain readable. Approval API/PWA views expose expiry.
- Approval consumption verifies persisted args plus `args_hash`, exact tool/args match, current policy, original per-task allowlist, current realm allowlist, and one-time status. Resume uses original `worker.input.allowed_tools`, intersected with construction/realm restrictions.
- Subprocess termination, timeout, or malformed completion after an approval has been consumed moves the task to `NEEDS_ATTENTION`, never blind retry. Already-executed approvals require human disposition.
- Wake-word commands return worker results to Celestia output; tray no longer discards them.
- PWA result display includes failed, canceled, and needs-attention outcomes. Failed `worker.failed`/`worker.needs_attention` output is visible.
- Local PWA startup honors private-transport and unrestricted-app realm settings without inventing transport. Non-loopback remains rejected. Token authentication remains mandatory.
- `paimon.pyw` personal-realm startup clears inherited realm/provider settings before applying `.env.personal`, realm data, realm skills, and realm env overrides.

### Decision Record: Unified Access (2026-12-13)

- The realm banner and links-only switcher provide unified access to isolated realms. They are not a coordinating superagent; task routing and delegation between realm workers is the next architecture milestone.
- No central shared account or cross-realm memory store. Each realm node remains the sole holder of its memory, ledger, approvals, skills, and credentials.
- The coordinator may hold only the minimum task state needed to route work and return results. Cross-realm prompts and results are not retained in shared memory by default.
- Cross-realm use is an explicit, visible choice per transfer, governed by data sensitivity and action risk. Office-sourced data moving to the personal realm requires per-transfer creator approval. Personal content handled in the office realm shows a notice before task submission that the realm runs on office infrastructure.
- Login uses a per-realm bearer token with optional “remember this device.” Expiry is client-side only and does not revoke a stolen token; rotating `PAIMON_API_TOKEN` revokes every device using that realm. Per-device revocable tokens are a planned stronger follow-up.
- Current phone access uses Cloudflare Tunnel quick-tunnel URLs, gated only by the Paimon bearer token; Cloudflare Access is not configured. These URLs change on restart, so realm switcher links and the personal LLM URL must be updated. Remembered tokens are scoped to the origin and do not carry to a changed hostname. Stable hostnames through a named tunnel on an owned domain or Tailscale Serve are deferred.
- Standards position (verified Dec 2026; re-verify before adopting): MCP for tools behind the existing allowlist and approval layer; A2A for delegation to other agents later via the protocol-neutral worker adapter; ACP has merged into A2A. OpenClaw is a design reference. OpenJarvis remains an optional isolated spike focused on local-model and hardware-aware engine routing for a personal laptop or server.
- **Next Milestone: Cross-Realm Task Routing.** A coordinator routes tasks to an available personal or office worker, shows where the task ran, and returns the result while respecting realm boundaries and the cross-realm rule above.

### Ollama Tunnel Status

- The office Ollama tunnel is working with cloudflared's `--http-host-header 127.0.0.1:11434` rewrite, which supplies the local Host header Ollama requires. Ollama has no native authentication; adding tunnel authentication is deferred for now at the user's direction.

### Slice 17 Details

- Realm-scoped subprocess settings clear inherited realm-configurable environment values before loading the selected env file.
- Managed subprocesses share only that realm's memory, ledger, approval, and skills paths.
- Approval resume starts a fresh child and still consumes the exact approved tool call through the existing approval store.
- Cancellation terminates the worker process tree on Windows and the worker process on other platforms.
- The subprocess worker/API and task-cancel route are opt-in; legacy entry points and server startup are unchanged.
- Historical checkpoint before the PWA work: validate the subprocess lifecycle, then add authenticated phone access, rate limits, audit logging, and visible realm identity. Current multi-realm UI work is recorded in the Decision Record above.

### Slice 18 Details

- `ui/pwa/` contains the responsive installable shell, session-only token entry, task and approval views, task cancellation, manifest, app icon, and offline shell cache.
- PWA assets are available only when `RealmConfig.pwa_enabled` is true; realm validation requires token authentication.
- API routes expose the realm name, tasks, and pending approval details in addition to existing status/events/submit/decision/cancel routes.
- API requests are limited per peer, capped at 1 MiB, and recorded to the realm's `audit.jsonl` without request bodies or credentials.
- Built-in HTTP server remains loopback-only and does not implement TLS. A private HTTPS overlay/reverse proxy must be configured separately before phone access; non-loopback API binding is rejected unless the realm explicitly enables PWA and private transport, and the built-in server still refuses that bind.

### Slice 19 Details

- Desktop tray and phone browser share the same PWA for task and approval review. Desktop voice and wake-word submissions use the same authenticated API and subprocess CLI worker.
- Managed daily briefing requests execute the existing deterministic read-only workflow directly, unless the realm tool allowlist explicitly excludes it.
- Approved tasks transition back to `running` before resumed work starts. The PWA opens the task response after completed submission or approval.
- Phone access still requires a separately configured private HTTPS transport; the built-in server remains loopback-only.

## Open Decisions

- Office egress policy and approved LLM endpoints.
- Local API stack and authentication/pairing mechanism.
- Windows sandbox technology for code-executing workers.
- Credential store choice.
- Retention, redaction, backup cadence, and restore-test schedule.
- Whether to authorize any OpenJarvis spike, and under which timebox.

## Decided (resolved)

- **Always-on host topology**: Office desktop is the always-on host for the office realm; personal laptop runs the personal realm on-demand. Office desktop also runs Ollama (`gemma4:12b`) for LLM inference used by both realms. Personal laptop LLM calls route to office Ollama over Cloudflare Tunnel. This topology is not set in code — it is a deployment choice documented here. Revisit if office desktop availability becomes a constraint.
- **TLS termination / private-overlay for phone access**: Cloudflare Tunnel quick-tunnel URLs are used for phone access to both realms, with the Paimon bearer token as the only access gate; Cloudflare Access is not configured. The quick URLs change on restart. Named tunnels on an owned domain and Tailscale Serve are deferred. The built-in PWA server remains loopback-only.
