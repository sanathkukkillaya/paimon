# skukkillaya-paimon

**PAIMON** — Personal Autonomous Intelligence for Memory & Operations Network. Windows 11.
Merged best-of-breed base combining four prior lineages (Antigravity, Claude, Codex, Cursor).

## Toolchain

- Python 3.11+ (venv on 3.14). `venv\` = project venv (in this sandbox it's a junction to a
  drive with space; `venv\Scripts\python.exe`). Deps in `requirements.txt`; offline local STT in
  `requirements-local-whisper.txt`. `setup.ps1` builds venv + installs. `run.bat` runs `paimon.py`
  with `venv\Scripts\python.exe`.
- **No package manifest in git besides requirements**; no lint/format CI. `.env` holds config +
  keys (git-ignored); `.env.example` is the template. No hardcoded API keys.
- **Tests:** `python -m unittest discover -s tests -v` (offline; fake LLM). Must keep passing.
- **Run:** `.\run.bat` console · `--voice` · `--service` · `--tray` · `--chat` · `paimon.pyw`.

## Layout

- `core/llm.py` — `LLMManager` (`LLMClient` alias): OpenAI-compatible backend swap via `.env`
  only; `get_response`/`stream_response`; never raises (returns `Error: ...`); local-proxy bypass.
- `core/orchestrator.py` — custom `Orchestrator`, no LangChain. think→act→observe, JSON tool
  calls; accepts Claude/Antigravity/Codex shapes; `extract_json`; `respond` + `execute_turn`.
- `core/memory.py` — persistent `history.json` + `facts.json` under `data/`.
- `core/config.py` — everything from `.env`. `core/voice.py`, `core/tts.py`, `core/wakeword.py`.
- `tools/` — `@register` registry; `pc_control`, `web_search`, `notes`, `system`.
  PC control is **safe**: no shell, metachar rejection, `ALLOWED_APPS`, screenshots sanitized.
- `ui/` — `pystray` tray + Tkinter `ChatWindow`. `paimon.py` entry.
- `core/skills.py` — Phase 8 skill loader (`load_skills`, `register_skill`, prompt injection);
  `core/persona.py` — personality (`PERSONALITY`/`CREATOR_NAME`).
- `skills/` — drop-in skills; example `briefing.py`.

## Conventions

- Sharp, witty, concise persona; **answers only to its creator** (`CREATOR_NAME`).
- Keep provider specifics inside `core/llm.py`. Keep secrets out of code; `.env` only.
- Preserve multi-shape tool-call tolerance + `Error:` strings + graceful degradation when
  optional deps (sounddevice/pyttsx3/pystray/faster-whisper/Pillow/psutil) are missing.
- Windows-safe: no shell invocation for app launching; secrets passed via env, never embedded.
- **SRM Remedy / Secret-scanning hygiene:** Never commit real secrets, `.env*` files (except `.env.example`), or static high-entropy/base64/token-shaped literals (e.g. `pmn_...`, `gsk_...`, `sk-...`, or static base64 strings like RFC test vectors) even in tests or docs—they trigger SRM Remedy (`Remedy.Prevent`). Always generate test keys, nonces, and tokens dynamically at runtime (e.g. `os.urandom`, `base64.b64encode(...)`, or short non-secret placeholders). If SRM flags a commit, fix and `git commit --amend` immediately before any follow-up commits.

## Phase status

Merged base targeting **Phases 1–8** working. **Phase 8** done: `core/persona.py`
(persona + `PERSONALITY`/`CREATOR_NAME`, sharp/witty/concise, answers-only-to-creator)
+ **skill system** (`core/skills.py` + `skills/`, drop-in `*.py`, `@register` tools +
`register_skill`, `load_skills`, prompt injection; example `skills/briefing.py`;
`/skills`; `forget_fact`). Persistent memory + voice + wake word + tray carried over.

## Multi-harness review

- Shared instructions live in `AGENTS.md`; `CLAUDE.md` imports `@AGENTS.md` for Claude Code.
- Read-only council review across Claude Code, Codex, Antigravity CLI (`agy`), and OpenCode:
  `.\scripts\cross-review.ps1 -Prompt "..." -Agents claude,codex,antigravity,opencode`.
  Existing drafts use `-DraftFile`. Full setup, artifacts, safety, and native harness commands:
  `docs/multi-agent-review.md`.
- Interactive shared-file council without headless mode:
  `.\scripts\start-council.ps1 -Prompt "..."`. It opens selected harnesses, creates per-agent
  answer/review instructions and outputs under `.agent-reviews/`, then provides synthesis
  instructions. Requires scoped output-file permission for no-copy/paste artifacts.
- Generated runs are under git-ignored `.agent-reviews/`; do not read secrets or commit artifacts.
- `.opencode/agents/reviewer.md` is an explicit read-only reviewer used by scripted OpenCode runs.
