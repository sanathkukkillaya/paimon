"""Stdlib-only helpers for preventing parent settings leaking between realms."""
from __future__ import annotations

import os


REALM_CONFIG_KEYS = frozenset({
    "PROJECT_NAME", "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "LLM_TEMPERATURE",
    "LLM_MAX_TOKENS", "LLM_REASONING_EFFORT", "CREATOR_NAME", "PERSONALITY",
    "MAX_TOOL_STEPS", "HISTORY_MESSAGES", "ALLOWED_APPS", "STT_BACKEND", "STT_BASE_URL",
    "STT_API_KEY", "STT_MODEL", "STT_LANGUAGE", "GROQ_API_KEY", "LOCAL_WHISPER_MODEL",
    "LOCAL_WHISPER_DEVICE", "LOCAL_WHISPER_COMPUTE", "LOCAL_WHISPER_DIR", "VOICE_SAMPLE_RATE",
    "VOICE_DEVICE", "VOICE_LANGUAGE", "VOICE_PROMPT", "VOICE_MIN_PEAK", "TTS_BACKEND",
    "TTS_RATE", "TTS_VOICE", "TTS_MAX_CHARS", "TTS_ENABLED", "WAKE_PHRASE",
    "WAKE_CHECK_DURATION", "WAKE_ENERGY_THRESHOLD", "PAIMON_API_TOKEN",
    "PAIMON_PWA_ENABLED", "PAIMON_TOKEN_AUTH_ENABLED", "PAIMON_PRIVATE_TRANSPORT_ENABLED",
    "PAIMON_API_PORT", "PAIMON_DATA_DIR", "PAIMON_SKILLS_DIR",
    "PAIMON_WORKSPACE_PATHS", "PAIMON_NOTES_DIR",
    "PAIMON_APPROVAL_EXPIRY_SECONDS",
    "PAIMON_REALM_LABEL", "PAIMON_REALM_COLOR", "PAIMON_REALM_LINKS", "PAIMON_REALM_NOTICE",
    "PAIMON_ALLOWED_ORIGINS", "ALLOWED_ORIGINS",
    "PAIMON_PEER_TOKENS", "PAIMON_CROSS_REALM_ENABLED", "PAIMON_HOME_REALM",
    "PAIMON_RELAY_URL", "PAIMON_RELAY_SECRET", "PAIMON_RELAY_ENABLED",
    "PAIMON_ENV_FILE",
})


def clear_realm_settings(environment: dict[str, str]) -> dict[str, str]:
    """Copy an environment while removing values owned by a realm env file."""
    clean = dict(environment)
    for key in REALM_CONFIG_KEYS:
        clean.pop(key, None)
    for key in [k for k in clean if str(k).upper().startswith("PAIMON_PEER_TOKEN_")]:
        clean.pop(key, None)
    return clean


def current_clean_environment() -> dict[str, str]:
    return clear_realm_settings(os.environ)
