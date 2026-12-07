# PAIMON
**P**ersonal **A**utonomous **I**ntelligence for **M**emory & **O**perations **N**etwork

A Jarvis-style personal AI assistant for Windows 11. Always available, voice-capable,
able to control your PC, search the web, and remember you across sessions.

This repo is the **merged best-of-breed base**, combining the furthest progress of four
PAIMON lineages (built in parallel with Antigravity IDE, Claude Code, Codex, Cursor):

- **Antigravity** → furthest along (~Phase 6): system tray + popup chat window, wake word,
  voice, TTS, streaming, detached background launch, rich PC control, safe app launching.
- **Claude** → robust orchestrator + persistent memory + tool registry + safety allowlist
  + **local-whisper** (faster-whisper) voice + offline tests + `setup.ps1`/`run.bat`.
- **Codex** → clean provider-agnostic LLM abstraction, accepted tool-call shapes, web-search robustness.
- **Cursor** → creator-name persona, minimal console base.

Personality: **sharp, witty, capable. Concise. Slight dry humor. Answers only to its creator.**

---

## Quick start (Windows 11 + PowerShell)

```powershell
cd D:\sandbox\skukkillaya-paimon
powershell -ExecutionPolicy Bypass -File .\setup.ps1          # creates venv, installs deps, copies .env
#   ... or .\setup.ps1 -LocalWhisper   to also install offline speech-to-text
notepad .env                                                  # set LLM_MODEL; add keys; set CREATOR_NAME
.\run.bat                                                     # console chat
```

Make sure your local LLM is running, e.g. Ollama:

```powershell
ollama serve
ollama pull gemma4:12b      # then LLM_MODEL=gemma4:12b in .env
ollama list                 # see what's installed
```

## The brain is swappable — `.env` only

`core/llm.py` is a thin abstraction over **any OpenAI-compatible** `/chat/completions` endpoint.
Nothing else in the project changes when you swap providers. **No hardcoded API keys.**

| Backend | `LLM_BASE_URL` | `LLM_API_KEY` | `LLM_MODEL` | Cost |
|---|---|---|---|---|
| **Local Ollama** | `http://localhost:11434/v1` | `ollama` | `gemma4:12b` | free |
| **LM Studio** | `http://localhost:1234/v1` | `lm-studio` | any loaded | free |
| **vLLM** | `http://localhost:8000/v1` | `vllm` | any | free |
| **Google AI Studio** | `https://generativelanguage.googleapis.com/v1beta/openai` | your key | `gemini-2.0-flash` | 1,500 free req/day |
| **Groq** | `https://api.groq.com/openai/v1` | `gsk_...` | `llama-3.3-70b-versatile` | fast + free tier; free Whisper |
| **OpenRouter** | `https://openrouter.ai/api/v1` | your key | any | 50 free req/day (testing) |

On local backends, proxy env vars are bypassed (`trust_env=False`, `NO_PROXY`) so corporate
firewalls/VPNs can't hijack `localhost`. See `.env.example` for every option.

## Running modes

```powershell
.\run.bat                 # console chat (Phase 1) + persistent memory
.\run.bat --voice         # + push-to-talk voice input + spoken replies (Phase 4)
.\run.bat --service       # always-listening 'Hey PAIMON' wake word (Phase 5)
.\run.bat --tray          # system tray icon + optional popup chat (Phase 6)
.\run.bat --chat          # tray + popup chat opened immediately
.\run.bat --tray --listen # tray + start wake word immediately
pythonw paimon.pyw        # windowless tray + wake word (no console)
```

Console commands: `/voice [auto|devices|device <id>|test|status]`, `/tts [on|off|status]`,
`/facts`, `/reset`, `/skills`, `/service`, `/tray`, `/help`, `/exit`.

## Voice

- **Speech-to-text (Phase 4)**: Groq Whisper (cloud, free tier, `GROQ_API_KEY`) **or** local
  offline **faster-whisper** (`STT_BACKEND=local`, `pip install -r requirements-local-whisper.txt`,
  `LOCAL_WHISPER_MODEL=base.en`, **offline-first cache**, PyAV `metadata_errors` version-mismatch fixed).
  `STT_BACKEND=auto` picks Groq if a key is set, else local. Any OpenAI-compatible
  `/audio/transcriptions` endpoint works via `STT_BASE_URL`/`STT_API_KEY`.
- **Speech-out**: `pyttsx3`, falling back to Windows' built-in **PowerShell SAPI** voices
  (needs no Python packages). `TTS_BACKEND=auto|pyttsx3|powershell`, `TTS_VOICE`, `TTS_RATE`,
  `TTS_MAX_CHARS`, `TTS_ENABLED`.
- `python -m core.voice` lists microphones + voices and shows the active STT backend.
- **Wake word (Phase 5)**: energy-based VAD + STT; matches `Hey PAIMON`, `Hello PAIMON`, `Hi PAIMON`, `PAIMON`.
  Tunables: `WAKE_PHRASE`, `WAKE_CHECK_DURATION`, `WAKE_ENERGY_THRESHOLD`, `VOICE_DEVICE`, `VOICE_MIN_PEAK`.
  Prints `[Wake check heard: "..."]` / `[Wake word detected: "..."]`; auto-opens only on match.
- **Voice device selection** (`/voice device <id|name>`, `VoiceInput.set_device`): applied to
  push-to-talk, **tray UI**, and **wake word**; **persisted** to `data/voice_device.json`
  (remembered across sessions; name-first restore; `/voice device default` clears).
  Precedence: saved selection → `VOICE_DEVICE` env → system default.
- **UI voice device picker**: tray **Microphone** submenu (System default / pick a mic /
  Refresh microphones) and popup-chat **Mic:** dropdown; both persist on the same shared
  instance used by voice commands + wake word.

## Architecture — custom orchestrator (no LangChain)

```
paimon.py ──► core/orchestrator.py ──► core/llm.py ──► any OpenAI-compatible endpoint
     │              │   think -> act -> observe loop (max MAX_TOOL_STEPS)
     │              ▼
     │        tools/ registry ──► pc_control / web_search / notes / system (+ skills/)
     ▼
core/memory.py  (Phase 7: persistent history + durable facts in data/)
```

**Orchestrator** (`core/orchestrator.py`): LLM gets user input + tool list, replies in JSON;
orchestrator runs the tool, feeds the result back, repeats, returns final concise reply.
Plain-text accepted. `extract_json`; one corrective retry; unknown tools/bad args reported;
`MAX_TOOL_STEPS`. Accepted shapes (merged): `{"action":"tool","tool":...,"args":...}`,
`{"tool":...,"args"|"parameters":...}`, `{"action":"final","answer":...}`. Optional
`status_callback` + `stream_callback`. `respond()` (persistent memory) + `execute_turn()`.
`Orchestrator(memory)` (Claude) and `Orchestrator(llm)` (Antigravity/Codex) both work.

## Tools (`tools/`, `@register`)

| Tool | What |
|---|---|
| `web_search` | DuckDuckGo (`ddgs`, no key; `requests` HTML fallback). `query`, `max_results`. |
| `open_app` / `open_application` | Safe app open. **Allowlist** `ALLOWED_APPS`; curated Windows 11 aliases; `*` to disable; no shell; metachar rejection. |
| `take_screenshot` | PNG to `data/screenshots/` (Pillow); safe basename. |
| `get_system_status` / `system_status` | CPU, RAM, disks, uptime, battery (psutil). |
| `current_time` | Current local date/time. |
| `remember_fact` | Save durable fact → `data/facts.json`, injected into every prompt. |
| `recall_facts` | List remembered facts. |
| `forget_fact` | Remove a remembered fact. |
| `daily_briefing` | Example Phase-8 skill tool. |

Add a tool: `@register("name","desc","args", confirm=...)`. `confirm=True` requires approval.
PC control is **safe**: no shell, no shell metacharacters, allowlisted names/aliases,
`os.startfile`/PATH, sanitized screenshots, read-only status.

## Phase 8 — personality + skill system

**Personality** (`core/persona.py`): one place for PAIMON's voice. Sharp, witty, capable,
concise, slight dry humor; **answers only to its creator** (`CREATOR_NAME`). Tune via `.env`:
`PERSONALITY`, `CREATOR_NAME`, `PROJECT_NAME`. Injected at the top of the system prompt; can't
override the JSON tool protocol or the creator rule.

**Skills** (`core/skills.py` + `skills/`): drop-in modular skills, no framework. A skill is a
single `skills/*.py`, discovered + imported once by `load_skills()` (from `Orchestrator`;
`/skills`); broken skills logged + skipped. A skill can `@register` tools and/or
`register_skill(name, description, instructions, tools, module=...)`, or set module attrs
`SKILL_NAME`/`SKILL_DESCRIPTION`/`SKILL_INSTRUCTIONS`/`SKILL_TOOLS`, or `SKILL=Skill(...)`/
`SKILL={...}`; instructions injected under "**Active skills:**". Example `skills/briefing.py`.
`core.skills.skills()` / `get_skill()` / `skill_instructions()`. See `skills/README.md`.
`confirm=True` for risky tools. `/facts`, `/reset`, `forget_fact` for memory.

**Test:** `python -m unittest discover -s tests -v` (**45** offline tests, incl. `tests/test_skills.py`).

## Memory (Phase 7)

`core/memory.py` — file-backed under `data/`: `history.json` (trimmed `HISTORY_MESSAGES`) +
`facts.json`. `/reset` clears history, keeps facts. `/facts`, `/forget_fact`. `remember_fact`
lets the assistant store facts itself. Plus `data/voice_device.json`, `data/paimon_ui.log`.

## PC control (Phase 3) safety

Open apps **safely**: no shell, no shell metacharacters, allowlisted names/aliases,
Windows `os.startfile`/PATH. `ALLOWED_APPS` in `.env`. Screenshots sanitized. Status read-only.
PC/UI/audio imports are lazy so text-only use needs no audio/UI deps.

## Requirements

```
openai  python-dotenv  requests  httpx          # brain
psutil  Pillow                                   # PC control
ddgs                                             # web search (requests fallback)
sounddevice  pyttsx3                             # voice (optional; graceful degradation)
pystray  Pillow                                  # tray UI (optional)
faster-whisper                                   # local offline STT (optional extra)
```

`setup.ps1` installs into `venv\`. `run.bat` always uses `venv\Scripts\python.exe`.

## Test (no LLM needed)

```powershell
.\venv\Scripts\activate
python -m unittest discover -s tests -v
```

## Folder structure

```
D:\sandbox\skukkillaya-paimon\
├── core\
│   ├── llm.py           model abstraction, swap backends via .env
│   ├── orchestrator.py  think -> act -> observe, JSON tool calls
│   ├── memory.py        persistent conversation memory + facts
│   ├── config.py        all settings from .env
│   ├── persona.py       Phase 8 personality
│   ├── skills.py        Phase 8 skill loader
│   ├── voice.py         speech-to-text (Groq/local) + TTS + VoiceInput
│   ├── tts.py           TTS class (speak / speak_async / check_ready)
│   └── wakeword.py      'Hey PAIMON' wake-word service
├── tools\               @register registry; pc_control, web_search, notes, system
├── skills\              Phase 8 drop-in skills; example briefing.py
├── ui\                  system tray + optional chat window (Phase 6)
├── data\                memory, logs, screenshots, voice_device.json
├── tests\               offline unit tests (45)
├── venv\                Python virtual environment
├── .env                 all API keys and backend config (git-ignored)
├── .env.example
├── paimon.py            main entry point
├── paimon.pyw           windowless tray launcher
├── requirements.txt
├── requirements-local-whisper.txt
├── run.bat / setup.ps1
```

## Roadmap

- Phase 1 Console chat ✅ · Phase 2 Web search ✅ · Phase 3 PC control ✅ ·
  Phase 4 Voice ✅ (Groq + local Whisper) · Phase 5 Wake word + background service ✅ ·
  Phase 6 System tray + chat window ✅ · Phase 7 Persistent memory ✅ ·
  Phase 8 Personality refinement + **skill system** ✅
- Next: persistent **Windows autostart** for the background service; framework swap only if needed.

## Notes from the merge

- `core/llm.py` `LLMManager` (`LLMClient` alias) — provider-agnostic; `get_response`,
  `stream_response`, graceful `Error:` strings, `reasoning_effort`, local-proxy bypass.
- `Orchestrator(memory)` (Claude) and `Orchestrator(llm)` (Antigravity/Codex) both work.
- Voice exposes both a functional API (`listen`/`speak`/`transcribe`) and `VoiceInput`.
- PC-control names: `open_app`+`open_application`, `get_system_status`+`system_status`.
