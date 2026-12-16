"""Wake-word service (Phase 5): always-listening 'Hey PAIMON'.

Energy-based VAD with a pre-roll buffer -> short clips -> STT -> wake-pattern
match. On wake: inline command or listen-for-command, then orchestrator +
spoken reply. Merged from the Antigravity lineage.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque

from . import config
from .llm import LLMManager
from .orchestrator import Orchestrator
from .tts import TTS
from .voice import VoiceInput

try:
    import sounddevice as sd
except Exception:  # noqa: BLE001 - no audio library; service degrades gracefully
    sd = None


class WakeWordService:
    """Continuously listens for wake phrases like 'Hey PAIMON'."""

    WAKE_PATTERNS = [
        r"\b(?:hey|hi|hello|ok|okay)[,.\s]+(?:p[ae]i?mon|p[ae]y\s*m[aeo]n|p[iy]\s*m[aeo]n|pie\s*m[aeo]n|bay\s*m[aeo]n)\b",
        r"\b(?:p[ae]i?mon|p[ae]ymon|peymon|pymon|pimon)\b",
    ]

    def __init__(
        self,
        llm=None,
        orchestrator=None,
        voice=None,
        tts=None,
        history=None,
        history_lock=None,
        on_wake=None,
        on_user_message=None,
        on_assistant_message=None,
        on_status=None,
        on_transcript=None,
        on_command=None,
        announce_startup=True,
    ):
        self.voice = voice or VoiceInput()
        self.tts = tts or TTS()
        self.llm = llm or LLMManager()
        self.orchestrator = orchestrator or Orchestrator(self.llm)
        if history is not None:
            self.history = history
        elif getattr(self.orchestrator, "memory", None) is not None:
            self.history = self.orchestrator.memory.messages()
        else:
            self.history = []
        self.history_lock = history_lock or threading.Lock()
        self.on_wake = on_wake
        self.on_user_message = on_user_message
        self.on_assistant_message = on_assistant_message
        self.on_status = on_status
        self.on_transcript = on_transcript  # (transcript, matched) -> None; diagnostic only, never opens/starts anything
        self.on_command = on_command
        self.announce_startup = announce_startup
        self.running = False
        self._stop_event = threading.Event()
        self.wake_check_duration = config.WAKE_CHECK_DURATION
        self.wake_energy_threshold = config.WAKE_ENERGY_THRESHOLD

    def _matches_wake_word(self, text: str) -> tuple[bool, str]:
        """(matched, remaining_command) if text contains a wake phrase."""
        if not text:
            return False, ""
        for pattern in self.WAKE_PATTERNS:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                remaining = text[match.end():].strip()
                remaining = re.sub(r"^[,.\s!?]+", "", remaining).strip()
                return True, remaining
        return False, ""

    def _listen_for_wake_word(self) -> str | None:
        """Record a short clip on speech energy; return command after wake phrase, or None."""
        if sd is None or not self.voice.stt_ready():
            time.sleep(0.5)
            return None

        block_duration = 0.1
        block_size = int(self.voice.sample_rate * block_duration)
        check_frames = max(1, round(self.wake_check_duration / block_duration))
        pre_roll: deque = deque(maxlen=3)

        try:
            with sd.RawInputStream(
                device=self.voice.device,
                samplerate=self.voice.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=block_size,
            ) as stream:
                while not self._stop_event.is_set():
                    data, _ = stream.read(block_size)
                    raw_chunk = bytes(data)
                    rms = self.voice._pcm_rms(raw_chunk)

                    if rms < self.wake_energy_threshold:
                        pre_roll.append(raw_chunk)
                        continue

                    frames = list(pre_roll) + [raw_chunk]
                    pre_roll.clear()
                    for _ in range(check_frames - 1):
                        if self._stop_event.is_set():
                            return None
                        chunk, _ = stream.read(block_size)
                        frames.append(bytes(chunk))

                    try:
                        wav_buf = self.voice._frames_to_wav_bytes(frames)
                    except ValueError:
                        continue

                    transcript = self.voice.transcribe_audio(wav_buf)
                    clean = transcript.strip()
                    if not clean or clean.startswith("Error:"):
                        continue

                    matched, remaining = self._matches_wake_word(clean)

                    # Always PRINT what was heard (console + data/paimon_ui.log in tray/pythonw).
                    if matched:
                        print(f'[Wake word detected: "{clean}"]', flush=True)
                    else:
                        print(f'[Wake check heard: "{clean}"]', flush=True)

                    # Forward as diagnostic ONLY (does not open chat or start anything).
                    if self.on_transcript:
                        try:
                            self.on_transcript(clean, matched)
                        except Exception:
                            pass

                    # Auto-open / process ONLY when the wake word actually matches.
                    if matched:
                        return remaining
        except Exception as e:  # noqa: BLE001
            print(f"[Wake word listener error: {e}]")
            time.sleep(0.5)
            return None

        return None

    def _emit_status(self, text: str) -> None:
        print(f"[System: {text}]")
        if self.on_status:
            self.on_status(text)

    def _process_command(self, command_text: str) -> None:
        """Run a command through the orchestrator and speak the response."""
        print(f"\nYou (voice): {command_text}")
        if self.on_user_message:
            self.on_user_message(command_text)

        if self.on_command:
            try:
                result = self.on_command(command_text) or {}
                state = result.get("state", "failed") if isinstance(result, dict) else "failed"
                response = str(result.get("message", "")) if isinstance(result, dict) else str(result)
                if state == "waiting_approval":
                    response = "I need your approval. Open Paimon to review the pending action."
                elif state != "complete":
                    response = response or "I could not complete that task."
                    if self.on_assistant_message:
                        self.on_assistant_message(response, is_error=True)
                    self.tts.speak("I encountered an error processing that request.")
                    return
                if self.on_assistant_message:
                    self.on_assistant_message(response, is_error=False)
                if response:
                    self.tts.speak(response)
            except Exception as exc:  # noqa: BLE001 - voice task errors are surfaced to the user
                response = f"Error: {exc}"
                if self.on_assistant_message:
                    self.on_assistant_message(response, is_error=True)
                self.tts.speak("I encountered an error processing that request.")
            return

        with self.history_lock:
            self.history.append({"role": "user", "content": command_text})
            snapshot = list(self.history)

        response = self.orchestrator.execute_turn(snapshot, status_callback=self._emit_status)

        if response.startswith("Error:"):
            print(f"PAIMON: {response}")
            with self.history_lock:
                if self.history and self.history[-1].get("content") == command_text:
                    self.history.pop()
            if self.on_assistant_message:
                self.on_assistant_message(response, is_error=True)
            self.tts.speak("I encountered an error processing that request.")
            return

        print(f"PAIMON: {response}")
        with self.history_lock:
            self.history.append({"role": "assistant", "content": response})
            if len(self.history) > config.HISTORY_MESSAGES:
                del self.history[: -config.HISTORY_MESSAGES]
            memory = getattr(self.orchestrator, "memory", None)
            if memory is not None:
                memory.add("user", command_text)
                memory.add("assistant", response)

        if self.on_assistant_message:
            self.on_assistant_message(response, is_error=False)

        # Speak synchronously so mic listening does not pick up PAIMON's own TTS.
        self.tts.speak(response)

    def run(self) -> None:
        """Main service loop - listens for wake word, records commands, responds."""
        ready, detail = self.voice.check_ready()
        if not ready:
            print(f"Cannot start service: {detail}")
            if self.on_status:
                self.on_status(detail)
            return

        _, tts_detail = self.tts.check_ready()
        dev_id, dev_name = self.voice.get_active_device_info()

        print("=" * 70)
        print(f"  {config.PROJECT_NAME} - Service Mode (always listening)")
        print("=" * 70)
        print(f"  LLM: {self.llm.base_url} ({self.llm.model})")
        print(f"  Mic: [{dev_id}] {dev_name}")
        print(f"  TTS: {tts_detail}")
        print(f"  Wake phrase: '{config.WAKE_PHRASE}' (also 'Hello PAIMON' / 'PAIMON')")
        print(f"  Energy threshold: {self.wake_energy_threshold}")
        print("-" * 70)

        self.running = True
        self._stop_event.clear()
        if self.announce_startup:
            self.tts.speak(f"{config.PROJECT_NAME} online. Say {config.WAKE_PHRASE} to begin.")
        print("Listening for wake word... (Press Ctrl+C to stop)")

        try:
            while not self._stop_event.is_set():
                remaining_command = self._listen_for_wake_word()

                if self._stop_event.is_set():
                    break
                if remaining_command is None:
                    continue

                if self.on_wake:
                    self.on_wake()

                if remaining_command:
                    print("\n[Wake word detected with inline command]")
                    self._process_command(remaining_command)
                else:
                    print("\n[Wake word detected - listening for command...]")
                    if self.on_status:
                        self.on_status("Listening for command...")
                    self.tts.speak("Yes?")

                    if self._stop_event.is_set():
                        break

                    transcript = self.voice.listen_and_transcribe(auto_silence=True)
                    if self._stop_event.is_set():
                        break
                    if transcript.startswith("Error:"):
                        print(f"PAIMON: {transcript}")
                        self.tts.speak("I didn't catch that. Try again.")
                        continue
                    if not transcript.strip():
                        continue

                    self._process_command(transcript)

                if self.on_status:
                    self.on_status(f"Listening for '{config.WAKE_PHRASE}'...")
                print("\nListening for wake word... (Press Ctrl+C to stop)")

        except KeyboardInterrupt:
            pass
        finally:
            self.running = False
            self._stop_event.set()
            print("\nPAIMON: Service shutting down. Stay safe.")

    def stop(self) -> None:
        """Signal the service loop to stop."""
        self._stop_event.set()
