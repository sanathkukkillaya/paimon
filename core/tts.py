"""Text-to-speech helper (Antigravity-compatible `TTS` class).

Wraps `core.voice.speak` (pyttsx3 -> Windows PowerShell SAPI fallback) with a
simple speak/speak_async interface and a readiness check. Non-critical: speech
failures are swallowed.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import threading

from . import config, voice


class TTS:
    def __init__(self, enabled: bool | None = None):
        self.enabled = config.TTS_ENABLED if enabled is None else enabled

    def speak(self, text: str) -> None:
        """Speak synchronously (blocks until speech completes)."""
        if not self.enabled or not text or not text.strip():
            return
        try:
            voice.speak(text)
        except Exception:
            pass  # TTS is non-critical

    def speak_async(self, text: str) -> threading.Thread:
        """Speak in a background thread (non-blocking)."""
        t = threading.Thread(target=self.speak, args=(text,), daemon=True)
        t.start()
        return t

    def check_ready(self) -> tuple[bool, str]:
        """Quick check whether TTS is functional."""
        if not self.enabled:
            return False, "TTS is disabled (TTS_ENABLED=false in .env)."
        backend = config.TTS_BACKEND.strip().lower()
        if backend == "powershell":
            if sys.platform.startswith("win") and shutil.which("powershell"):
                return True, f"Ready (PowerShell SAPI, rate: {config.TTS_RATE})"
            return False, "PowerShell TTS backend requires Windows PowerShell."
        if backend == "pyttsx3":
            try:
                import pyttsx3  # noqa: F401

                return True, f"Ready (pyttsx3, rate: {config.TTS_RATE})"
            except Exception:
                return False, "TTS_BACKEND=pyttsx3 is configured, but pyttsx3 is not installed."
        if backend == "auto":
            try:
                import pyttsx3  # noqa: F401

                return True, f"Ready (pyttsx3, rate: {config.TTS_RATE})"
            except Exception:
                if sys.platform.startswith("win") and shutil.which("powershell"):
                    return True, f"Ready (PowerShell SAPI fallback, rate: {config.TTS_RATE})"
            return False, "No TTS backend available (install pyttsx3; Windows PowerShell needed for fallback)."
        return False, f"Unknown TTS_BACKEND '{config.TTS_BACKEND}'. Use auto, pyttsx3 or powershell."

    def list_voices(self) -> list[str]:
        """Best-effort list of installed voice names."""
        try:
            import pyttsx3

            return [v.name for v in pyttsx3.init().getProperty("voices")]
        except Exception:
            if sys.platform.startswith("win"):
                try:
                    r = subprocess.run(
                        [
                            "powershell", "-NoProfile", "-NonInteractive", "-Command",
                            "Add-Type -AssemblyName System.Speech; "
                            "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices() "
                            "| ForEach-Object { $_.VoiceInfo.Name }",
                        ],
                        capture_output=True, text=True, timeout=10,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    return [v.strip() for v in r.stdout.strip().splitlines() if v.strip()]
                except Exception:
                    return []
            return []
