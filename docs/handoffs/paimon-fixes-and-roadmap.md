# PAIMON Fixes & Personal-Agent Roadmap (Multi-Harness Handoff)

Date: 2026-12-16
Branch: `codex/realm-switcher-ui`
Checkout: `D:\Sandbox\skukkillaya-paimon`

This document is the single cross-harness handoff for Gemini (Antigravity), Claude Code, Codex, and OpenCode. If a session hits token/capacity limits, any other harness can read `AGENTS.md`, `docs/celestia-plan.md`, and this file to continue from the exact unchecked item.

---

## Verification & Environment Notes

- **Offline test suite** (run from repo root):
  ```powershell
  .\venv\Scripts\python.exe -m unittest discover -s tests -v
  ```
  *(In sandboxed Antigravity runs, `venv` is a junction to `C:\paimon-venv`, so running `.\venv\Scripts\python.exe` requires running outside the sandbox.)*
- **Live web search smoke check**:
  ```powershell
  .\venv\Scripts\python.exe -c "from tools.web_search import web_search; print(web_search('python programming', 3))"
  ```
- **Live managed lifecycle check** (requires running `pwa_server.py --realm office` + Ollama):
  ```powershell
  # Set PAIMON_API_BASE_URL and PAIMON_API_TOKEN for the office realm first.
  .\venv\Scripts\python.exe scripts\lifecycle_check.py `
    --realm office `
    --llm-profile "Ollama office" `
    --model gemma4:12b `
    --approvals-file data\realms\office\approvals.json `
    --poll-interval 2.0 `
    --approval-prompt "Use web_search exactly once to search for the exact phrase 'Paimon lifecycle check'. After receiving the result, summarize it and finish. Do not call any more tools."
  ```
- **Do not** commit `.env*`, `.agent-reviews/`, or `data/` runtime files; stage only source, test, and doc changes per task.

---

## Track A: Immediate Bug Fixes & Minor Gaps

### A1. Orchestrator `WAITING_APPROVAL` Pause + Worker State Guard + `lifecycle_check.py`
- **Status**: `[x]` Completed (`17f8b46`)
- **Root causes observed**:
  1. `core/orchestrator.py` (`_run_turn`): when `_run_tool` returns `WAITING_APPROVAL [...]`, `_run_turn` feeds that string back to the LLM and runs another 47-67s LLM turn (`summarizing` -> `thinking`) instead of pausing immediately.
  2. `core/worker_adapter.py` (`submit` / `resume_approval`): if the task was canceled/rejected while the child lingered in that extra turn, `submit()` overwrote `canceled` with `complete`.
  3. `scripts/lifecycle_check.py`: `--poll-interval 10.0` raced `PAIMON_APPROVAL_EXPIRY_SECONDS=10` in `.env.office`, causing `scenario_approval_resume` to submit approval after expiry; also `approval_record_status` returned `None` silently when `--approvals-file` pointed to another realm's file, and `scenario_approval_resume` didn't fail clearly when resume returned `state == "failed"`.
- **Implementation**:
  - `core/orchestrator.py`: add `stop_on_approval: bool = False` to `_run_turn`, `execute_turn`, and `respond`; when `True` and `_run_tool` creates/reuses a `WAITING_APPROVAL` response, return it immediately without another LLM call.
  - `core/worker_adapter.py`: pass `stop_on_approval=True` in `submit` and `resume_approval`; before writing `worker.completed`/`COMPLETE`, re-read ledger state and do not overwrite `waiting_approval`, `canceled`, `failed`, or `needs_attention`.
  - `scripts/lifecycle_check.py`: cap approval-polling sleep while waiting on a pending approval without hitting the 60 req/60s limit (poll `/approvals` every `min(poll_interval, 2.5)`s and avoid redundant `/tasks/{id}` calls on every tick), surface `failed`/`canceled` messages on resume, and raise a clear diagnostic if `--approvals-file` does not contain the approval ID.
- **Files**: `core/orchestrator.py`, `core/worker_adapter.py`, `scripts/lifecycle_check.py`, `tests/test_orchestrator.py`, `tests/test_paimon_worker_adapter.py`, `tests/test_lifecycle_check.py`.

### A2. `web_search` Proxy / Corporate Network Fallback & Diagnostics
- **Status**: `[x]` Completed (`a92fc60`)
- **Root causes observed**:
  1. `tools/web_search.py` (`_search_ddgs`): returns `[]` on empty results, and `web_search()` only falls back `if results is None:`, skipping fallback on empty `[]`.
  2. `ddgs>=9.0` uses `primp`, which fails with `HTTP 407 authenticationrequired` against corporate proxies (e.g. Skyhigh Secure Web Gateway).
  3. `_search_html()` (`html.duckduckgo.com/html/`) gets HTTP `202` anti-bot challenges and silently returns `None`, discarding all status codes and exception messages.
  4. `requests` against Bing RSS (`https://www.bing.com/search?q=...&format=rss`) returns `HTTP 200` cleanly through the corporate proxy.
- **Implementation**:
  - `tools/web_search.py`: fall back whenever `not results` (both `None` and `[]`); add `_search_bing_rss()` using `requests` + `xml.etree.ElementTree` (with `ProxyError` -> `trust_env=False` retry, adapted from Codex lineage); keep `_search_html()` as secondary fallback (also handling non-`<a>` snippet tags); preserve per-backend failure diagnostics if all backends fail.
- **Files**: `tools/web_search.py`, `tests/test_web_search.py`.

### A3. Voice Prompt/Filtering, WakeWord Error Skip, TTS Label, & Tray Mic Checkmark
- **Status**: `[x]` Completed (`17e1e85`)
- **Root causes observed**:
  1. `core/voice.py`: `transcribe_groq()` and `transcribe_local()` dropped `VOICE_PROMPT` (`"PAIMON"`) and `no_speech_prob > 0.75` filtering (and `VOICE_LANGUAGE` fallback).
  2. `core/wakeword.py`: `_listen_for_wake_word()` does not skip empty/`"Error: ..."` transcripts, and standalone `--service` mode doesn't load/save `self.orchestrator.memory`.
  3. `core/tts.py`: `check_ready()` checks `backend == "auto"` in the PowerShell branch before `pyttsx3`, mislabeling `auto` as PowerShell fallback when `pyttsx3` is installed.
  4. `ui/tray.py`: `"System default"` mic checkmark captures `active_default` once instead of checking `self.voice.device is None` dynamically, and `select_microphone()` does not rebuild `self.icon.menu`.
- **Files**: `core/voice.py`, `core/wakeword.py`, `core/tts.py`, `ui/tray.py`, `tests/test_voice.py`.

### A4. PC Control Screenshot Test Artifact Cleanup
- **Status**: `[x]` Completed (`9ccefcb`; verified `tests/test_pc_control.py`, deleted `data/screenshots/evil.png`)
- **Root cause**: `tests/test_pc_control.py` (`test_screenshot_filename_sanitized`) calls `pc_control.take_screenshot("../../evil.png")` against the real `data/screenshots/` directory, leaving `data/screenshots/evil.png` on disk.
- **Implementation**: patch `pc_control.SCREENSHOTS_DIR` to a `tempfile.TemporaryDirectory()` in that test and delete `data/screenshots/evil.png`.
- **Files**: `tests/test_pc_control.py`, remove `data/screenshots/evil.png`.

---

## Track B: Making PAIMON Useful as a Personal Agent (Next Priorities)

These are ordered by daily-driver impact once Track A is committed:

1. **Multi-turn conversation memory in PWA / managed worker** (`[x]` Completed `8068398`)
   - Wire `self.orchestrator.memory` history into `PaimonWorkerAdapter.submit()` and `resume_approval()` (load prior turns on `execute_turn`, save completed user/assistant turns to `memory/history.json`), reload disk-backed history across subprocess runs (`core/memory.py`, `core/subprocess_worker.py`), expose authenticated `GET /api/conversation` and `POST /api/conversation/reset` in `core/local_api.py`, and render a conversation thread view in `ui/pwa/app.js` instead of only isolated task cards.
2. **PWA review UI for fact proposals** (`[x]` Completed `8d0d99b`)
   - Expose `Memory.fact_proposals()` and `Memory.decide_fact_proposal()` via authenticated `LocalPaimonApi` routes (`GET /api/facts/proposals`, `POST /api/facts/proposals/{id}`) and render approve/reject cards in `ui/pwa/` so phone/tray users can review learned facts without opening console mode.
3. **Useful personal-agent tools (policy-gated)** (`[x]` Completed)
   - Added policy-gated `READ_ONLY` local workspace/notes search & file reader tools (`tools/workspace.py`: `list_workspace_files`, `search_workspace`, `read_workspace_file`) scoped strictly to `PAIMON_NOTES_DIR` and `PAIMON_WORKSPACE_PATHS` (isolated via `core/realm_environment.py`) with traversal, symlink, UNC/ADS/NUL, and secret-file (`.env*`, keys, realm runtime JSON/JSONL) protections.
   - Added durable realm-local `ReminderStore` + safe CLI runner (`celestia/reminders.py`), policy-gated reminder tools (`tools/reminders.py`: `list_reminders` as `READ_ONLY`, `add_reminder`/`complete_reminder`/`dismiss_reminder` as `APPROVAL_REQUIRED`), daily briefing reminder surfacing (`skills/briefing.py`), and `core/windows_scheduler.py` (`schtasks.exe` helper + opt-in `--install-autostart` / `--uninstall-autostart` / `--autostart-status` CLI flags on `paimon.py` and `pwa_server.py` requiring explicit confirmation).
   - Added Stage 1+ inert skill-proposal workflow (`core/skill_proposals.py`, `tools/skills.py` `propose_skill`, console `/skill_proposals`/`/approve_skill`/`/reject_skill`, authenticated `LocalPaimonApi` routes for `/api/skills*` and `/api/reminders*` + consolidated `/api/state`, and strict-CSP React/A2UI PWA views rebuilt into `ui/pwa/dist/`).
4. **Cross-realm task routing** (`[x]` Completed `a50a0a2`)
   - Added cross-realm registry, fail-closed routing (`resolve_realm_route`), secret/token redaction (`redact_secrets`), and realm-local staged transfer store (`FileTransferStore`) in `celestia/cross_realm.py` plus host coordinator, authenticated peer transport, and office-to-personal transfer gating (`CrossRealmCoordinator`) in `core/cross_realm.py`.
   - Added policy-gated cross-realm tools (`tools/cross_realm.py`: `list_realms` as `READ_ONLY`, `ask_realm` as `APPROVAL_REQUIRED`) and host-only `cross_realm_transfer` risk tier in `celestia/policy.py` (blocked from direct model invocation in `core/orchestrator.py`).
   - Wired cross-realm delegation, office-to-personal approval resumption, and realm env scrubbing (`PAIMON_PEER_TOKENS`, `PAIMON_PEER_TOKEN_*`, `PAIMON_CROSS_REALM_ENABLED`, `PAIMON_HOME_REALM`) across `core/realm_environment.py`, `core/worker_adapter.py`, `core/managed_worker.py`, `core/realm_launcher.py`, `core/subprocess_worker.py`, `paimon.py`, and `pwa_server.py`.
   - Exposed `/api/cross-realm/realms`, `/api/cross-realm/transfers`, `cross_realm` state, and task `executing_realm` / `cross_realm` attribution in `core/local_api.py`, updated the React/A2UI PWA (`frontend/` + rebuilt `ui/pwa/dist/`) with a composer target-realm selector, cross-realm transfer approval cards, and Activity execution-realm badges under strict CSP, and added offline coverage in `tests/test_cross_realm.py`.
5. **Stable phone transport & per-device revocable tokens + multi-realm shell & pairing** (`[x]` Completed; base `4eadbfa` + multi-realm shell & pairing rework)
   - Base: salted-hash per-device token store (`celestia/tokens.py`), transport validation & named-tunnel/Tailscale scripts (`celestia/transport.py`), and metadata-only `audit.jsonl`.
   - Multi-realm shell & pairing: unauthenticated `GET /api/info`, `POST /api/pair` (bootstrap secret or single-use `pair_...` code), `POST /api/pair-codes`, `GET /api/devices`, `DELETE /api/devices/{id}`, `PAIMON_ALLOWED_ORIGINS` / `ALLOWED_ORIGINS` CORS enforcement in `core/local_server.py` (Option B + Option S), and multi-realm IndexedDB PWA shell (`frontend/src/lib/realmStore.ts`, `PairRealmView.tsx`, QR generation via `qrcode`, URL/paste/QR pairing & re-pair flow, rebuilt `ui/pwa/dist/`).
6. **SQLite ledger upgrade** (`[x]` Completed)
   - Upgraded `celestia/ledger.py` (`FileLedger` / `SqliteLedger`) and `celestia/approvals.py` (`FileApprovalStore` / `SqliteApprovalStore`) to SQLite in WAL mode (`PRAGMA journal_mode=WAL`, `busy_timeout`, `BEGIN IMMEDIATE` atomic transactions) with one-time migration from legacy `celestia-ledger.json` / `approvals.json`, atomic double-consume/decision guards, and per-operation connection closing for clean Windows teardown. Updated `core/realm_launcher.py` to default to `celestia-ledger.db` / `approvals.db`, `core/local_api.py` to query `list_events_by_type`, and `scripts/lifecycle_check.py` to read `.db` approval stores; covered by `tests/test_sqlite_ledger.py`.

---

## Contingency Protocol for Other Harnesses (Claude Code / Codex / OpenCode)

If the current agent stops due to token/capacity limits:
1. Run `git status` and `git log -n 5 --oneline` to see which Track A items (`A1`–`A4`) are already committed.
2. Check the `[ ]` / `[x]` status checkboxes in Track A above.
3. Pick up the next `[ ]` item, read its listed files, implement the spec, run:
   ```powershell
   .\venv\Scripts\python.exe -m unittest discover -s tests -v
   ```
4. Update the item's status to `[x]` with the commit SHA in this file and commit cleanly.
