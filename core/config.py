"""Central configuration. Everything comes from .env; no keys live in code."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
_managed_worker = os.getenv("PAIMON_MANAGED_WORKER") == "1"
_env_file_value = os.getenv("PAIMON_ENV_FILE", "").strip()
_env_file = Path(_env_file_value).expanduser() if _env_file_value else ROOT / ".env"
_managed_data_dir = os.getenv("PAIMON_DATA_DIR", "") if _managed_worker else ""
_managed_skills_dir = os.getenv("PAIMON_SKILLS_DIR", "") if _managed_worker else ""
load_dotenv(_env_file, override=_managed_worker)
if _managed_worker:
    # Realm paths selected by the host are authoritative over dotenv defaults.
    if _managed_data_dir:
        os.environ["PAIMON_DATA_DIR"] = _managed_data_dir
    if _managed_skills_dir:
        os.environ["PAIMON_SKILLS_DIR"] = _managed_skills_dir
    if _env_file_value:
        os.environ["PAIMON_ENV_FILE"] = _env_file_value

PROJECT_NAME = os.getenv("PROJECT_NAME", "PAIMON")

# ---------- Brain: any OpenAI-compatible endpoint ----------
# Swap providers by editing .env only; nothing else in the project changes.
#   Local Ollama:   LLM_BASE_URL=http://localhost:11434/v1   LLM_API_KEY=ollama
#   LM Studio:      LLM_BASE_URL=http://localhost:1234/v1    LLM_API_KEY=lm-studio
#   vLLM:           LLM_BASE_URL=http://localhost:8000/v1    LLM_API_KEY=vllm
#   Google AI:      LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai
#                   LLM_API_KEY=<key>  LLM_MODEL=gemini-2.0-flash
#   Groq:           LLM_BASE_URL=https://api.groq.com/openai/v1
#                   LLM_API_KEY=<gsk_...>  LLM_MODEL=llama-3.3-70b-versatile
#   OpenRouter:     LLM_BASE_URL=https://openrouter.ai/api/v1  LLM_API_KEY=<key>
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://localhost:11434/v1")
LLM_API_KEY = os.getenv("LLM_API_KEY", "ollama")
LLM_MODEL = os.getenv("LLM_MODEL", "gemma4:12b")
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.3"))
# Empty string = omit max_tokens entirely (let the backend decide).
LLM_MAX_TOKENS = os.getenv("LLM_MAX_TOKENS", "").strip() or None
# Reasoning effort passthrough; local backends default to "none", "" = backend default.
_is_local = "localhost" in LLM_BASE_URL or "127.0.0.1" in LLM_BASE_URL or "::1" in LLM_BASE_URL
LLM_REASONING_EFFORT = os.getenv("LLM_REASONING_EFFORT", "none" if _is_local else "").strip() or None

# ---------- Persona (Phase 8) ----------
# PAIMON answers only to its creator. Set CREATOR_NAME in .env (empty = "Creator").
CREATOR_NAME = os.getenv("CREATOR_NAME", "").strip() or "Creator"
# Tune the personality without touching code (default = sharp, witty, concise, dry humour).
PERSONALITY = os.getenv("PERSONALITY", "").strip()

# ---------- Orchestrator ----------
MAX_TOOL_STEPS = int(os.getenv("MAX_TOOL_STEPS", "4"))
HISTORY_MESSAGES = int(os.getenv("HISTORY_MESSAGES", "20"))

# ---------- Storage ----------
_data_env = os.getenv("PAIMON_DATA_DIR", "").strip()
DATA_DIR = Path(_data_env) if _data_env else ROOT / "data"
if not DATA_DIR.is_absolute():
    DATA_DIR = ROOT / DATA_DIR
DATA_DIR.mkdir(parents=True, exist_ok=True)
SCREENSHOTS_DIR = DATA_DIR / "screenshots"

_notes_env = os.getenv("PAIMON_NOTES_DIR", "").strip()
NOTES_DIR = Path(_notes_env).expanduser() if _notes_env else DATA_DIR / "notes"
if not NOTES_DIR.is_absolute():
    NOTES_DIR = ROOT / NOTES_DIR


def _parse_workspace_paths(raw: str) -> tuple[Path, ...]:
    paths: list[Path] = []
    seen: set[Path] = set()
    for part in str(raw or "").replace(os.pathsep, ";").split(";"):
        item = part.strip()
        if not item:
            continue
        candidate = Path(item).expanduser()
        if not candidate.is_absolute():
            candidate = ROOT / candidate
        resolved = candidate.resolve(strict=False)
        if resolved not in seen:
            seen.add(resolved)
            paths.append(resolved)
    return tuple(paths)


WORKSPACE_PATHS = _parse_workspace_paths(os.getenv("PAIMON_WORKSPACE_PATHS", ""))

# ---------- PC control ----------
# PAIMON may only open apps on this allowlist. name=command;name=command
# Unset/empty = built-in curated alias list (tools/pc_control.APP_ALIASES).
# Set ALLOWED_APPS in .env to replace it. ALLOWED_APPS=* disables the allowlist.

# ---------- Voice ----------
# Speech-to-text: any OpenAI-compatible /audio/transcriptions endpoint (Groq free tier)
# or local offline Whisper (faster-whisper).
STT_BACKEND = os.getenv("STT_BACKEND", "auto")  # auto | groq | local
STT_BASE_URL = os.getenv("STT_BASE_URL", "https://api.groq.com/openai/v1")
STT_API_KEY = os.getenv("STT_API_KEY") or os.getenv("GROQ_API_KEY", "")
STT_MODEL = os.getenv("STT_MODEL", os.getenv("WHISPER_MODEL", "whisper-large-v3-turbo"))
STT_LANGUAGE = os.getenv("STT_LANGUAGE", "en")  # empty = auto-detect
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")

# Local Whisper (faster-whisper): tiny.en < base.en < small.en < medium.en
LOCAL_WHISPER_MODEL = os.getenv("LOCAL_WHISPER_MODEL", "base.en")
LOCAL_WHISPER_DEVICE = os.getenv("LOCAL_WHISPER_DEVICE", "cpu")  # cpu | cuda
LOCAL_WHISPER_COMPUTE = os.getenv("LOCAL_WHISPER_COMPUTE", "int8")  # int8 (cpu) | float16 (cuda)
LOCAL_WHISPER_DIR = os.getenv("LOCAL_WHISPER_DIR", "")

# Microphone
VOICE_SAMPLE_RATE = int(os.getenv("VOICE_SAMPLE_RATE", "16000"))
VOICE_DEVICE = os.getenv("VOICE_DEVICE", "").strip()
VOICE_LANGUAGE = os.getenv("VOICE_LANGUAGE", "").strip() or None
VOICE_PROMPT = os.getenv("VOICE_PROMPT", PROJECT_NAME).strip() or None
VOICE_MIN_PEAK = int(os.getenv("VOICE_MIN_PEAK", "80"))

# Text-to-speech
TTS_BACKEND = os.getenv("TTS_BACKEND", "auto")  # auto | pyttsx3 | powershell
TTS_RATE = int(os.getenv("TTS_RATE", "185"))  # words per minute
TTS_VOICE = os.getenv("TTS_VOICE", "").strip()  # substring of a voice name, e.g. "Zira"
TTS_MAX_CHARS = int(os.getenv("TTS_MAX_CHARS", "600"))
TTS_ENABLED = os.getenv("TTS_ENABLED", "true").strip().lower() in ("true", "1", "yes")

# ---------- Wake word ----------
WAKE_PHRASE = os.getenv("WAKE_PHRASE", "Hey PAIMON")
WAKE_CHECK_DURATION = float(os.getenv("WAKE_CHECK_DURATION", "3.0"))
WAKE_ENERGY_THRESHOLD = float(os.getenv("WAKE_ENERGY_THRESHOLD", "100.0"))


def _parse_apps(raw: str) -> dict[str, str]:
    apps: dict[str, str] = {}
    for pair in raw.split(";"):
        if "=" in pair:
            name, target = pair.split("=", 1)
            if name.strip() and target.strip():
                apps[name.strip().lower()] = target.strip()
    return apps


_raw_allowed_apps = os.getenv("ALLOWED_APPS", "").strip()
# True => no allowlist; any app resolvable on this PC may be opened.
ALLOWED_APPS_UNRESTRICTED = _raw_allowed_apps == "*"
ALLOWED_APPS = _parse_apps(_raw_allowed_apps) if not ALLOWED_APPS_UNRESTRICTED else {}
