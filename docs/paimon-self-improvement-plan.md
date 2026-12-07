# Paimon Self-Improvement Implementation Plan

Status: staged implementation plan, not an external-product validation report.

This plan follows the council synthesis in `.agent-reviews/20261207-180817-721-eb89274653ef40b19586bd66696a1aae/final.md`.
External product and protocol claims remain unverified until checked against pinned upstream sources.

## Principles

- Paimon remains the main conversational agent and incumbent worker.
- Durable self-improvement is proposal-based and user-reviewed. Models may propose facts, skills, prompts, routing changes, or worker changes; trusted host code decides whether anything is activated.
- Safety policy, permissions, credential handling, sandbox rules, realm isolation, audit controls, and approval rules are immutable to learning.
- Candidate skills are inert text until explicitly reviewed and installed. Proposed skill changes must stay outside the active `skills/` loader directory and must not be generated as executable Python by the model.
- Regression evaluation and rollback planning precede activation of any durable behavior change.
- OpenJarvis is a separately isolated challenger spike only. It is not a dependency, runtime replacement, or import target for Paimon.
- Credentials and secrets stay out of prompts, model-visible arguments, task logs, proposal text, and generated artifacts.

## Staged Path

### Stage 0: Documented Baseline and Guardrails

- Keep the merged Phase 1-8 Paimon base working.
- Document that current external compatibility claims are unverified.
- Preserve existing entry points: console, voice, service, tray, chat, and `paimon.pyw`.
- Record handoffs under `docs/handoffs/` for multi-agent continuity.

### Stage 1: Reviewed Durable Facts

- Replace model-direct durable fact writes with pending fact proposals.
- Keep existing `facts.json` compatible: approved facts remain a plain list of strings.
- Add `fact_proposals.json` for pending/approved/rejected fact changes.
- Keep approval actions outside the tool registry so the model cannot approve its own proposal.
- Allow explicit user actions, such as console slash commands, to approve or reject proposals.
- Keep proposed skill changes inert; do not generate or execute Python skill files in this stage.

### Stage 2: Policy and Approval Foundation

- Add per-run tool allowlists and risk tiers in prompt presentation and dispatch.
- Add durable approval state for risky tool calls before execution.
- Ensure tray and wake-word paths cannot bypass approval-gated actions.
- Add tests for approval denial, approval replay resistance, and no model-visible approval tool.

### Stage 3: Realm-Aware Managed Mode

- Introduce one process and one data directory per realm.
- Validate realm config at startup and fail closed for unsafe combinations such as office realm with unrestricted app launching.
- Add pre-import env-file and skills-dir overrides before `core.config` and `core.skills` are loaded.
- Keep personal and office credentials, memory, skills, data, endpoints, and audit stores separate.

### Stage 4: Celestia Ledger and Worker Adapter

- Add a protocol-neutral ledger for tasks, events, and approvals.
- Run Paimon as a worker subprocess through an adapter contract.
- Store approval suspensions durably with exact tool name, arguments hash, readable summary, risk, and expiry.
- Resume only the approved exact action; send uncertain post-crash states to human attention instead of blind retry.

### Stage 5: Optional Challenger Spikes

- Author benchmark tasks before installing challengers.
- Run OpenJarvis, if authorized, in a separate environment with synthetic data, dummy credentials, egress logging, rollback checks, and telemetry review.
- Adopt a challenger only as a scoped worker after measured advantage and security gates pass.

## Current First Slice

The first implementation slice changes model-called fact tools from direct writes to review proposals:

- `remember_fact` creates a pending `remember` proposal.
- `forget_fact` creates a pending `forget` proposal when the fact exists.
- `Memory.decide_fact_proposal(...)` applies or rejects a proposal, but is not registered as a tool.
- Console slash commands expose human-only review: `/fact_proposals`, `/approve_fact <id>`, and `/reject_fact <id>`.

Validation command, not run in this slice:

```powershell
python -m unittest discover -s tests -v
```
