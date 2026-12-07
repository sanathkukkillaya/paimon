"""System tray app (Phase 6): tray icon + optional popup chat + wake word.

Merged from the Antigravity lineage. Requires `pystray` and `Pillow`.
"""
import signal
import threading

from PIL import Image, ImageDraw
import pystray
from pystray import MenuItem as Item

from core import config
from core.llm import LLMManager
from core.orchestrator import Orchestrator
from core.tts import TTS
from core.voice import VoiceInput
from core.wakeword import WakeWordService
from ui.chat_window import ChatWindow


def create_tray_icon_image(listening: bool = False) -> Image.Image:
    """64x64 PAIMON tray icon; green dot while wake-word listening is active."""
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    draw.ellipse((2, 2, 61, 61), fill=(15, 23, 42, 255), outline=(56, 189, 248, 255), width=4)
    draw.ellipse((13, 13, 50, 50), outline=(125, 211, 252, 255), width=2)
    draw.rectangle((24, 20, 29, 44), fill=(56, 189, 248, 255))
    draw.pieslice((24, 20, 42, 34), start=270, end=90, fill=(56, 189, 248, 255))

    dot_color = (34, 197, 94, 255) if listening else (148, 163, 184, 255)
    draw.ellipse((44, 44, 60, 60), fill=dot_color, outline=(15, 23, 42, 255), width=2)
    return img


class PaimonTrayApp:
    """Coordinates tray icon, optional popup chat window, voice, and wake word."""

    def __init__(
        self,
        llm: LLMManager = None,
        orchestrator: Orchestrator = None,
        voice: VoiceInput = None,
        tts: TTS = None,
        start_listening: bool = False,
        start_chat_open: bool = False,
    ):
        self.llm = llm or LLMManager()
        self.orchestrator = orchestrator or Orchestrator(self.llm)
        self.voice = voice or VoiceInput()
        self.tts = tts or TTS()

        self.history: list = []
        self.history_lock = threading.Lock()
        self.tts_enabled = False
        self.listening_active = False

        self._wake_service: WakeWordService | None = None
        self._wake_thread: threading.Thread | None = None
        self._start_listening = start_listening

        self.chat_window = ChatWindow(
            model_name=self.llm.model,
            on_submit=self._handle_text_submit,
            on_voice=self._handle_voice_button,
            on_clear=self._handle_clear_history,
            on_quit=self.quit,
            start_visible=start_chat_open,
            on_list_devices=self.list_microphones,
            on_select_device=self.select_microphone,
            on_get_active_device=self.active_mic_identifier,
        )

        self.icon = pystray.Icon(
            config.PROJECT_NAME,
            create_tray_icon_image(listening=False),
            f"{config.PROJECT_NAME} - Ready",
            menu=self._build_menu(),
        )

    def _build_menu(self):
        return pystray.Menu(
            Item("Open Chat", self._on_open_chat, default=True),
            Item("Voice Command", self._on_voice_menu),
            pystray.Menu.SEPARATOR,
            Item("Microphone", self._microphone_menu()),
            pystray.Menu.SEPARATOR,
            Item(
                f"Wake Word ({config.WAKE_PHRASE})",
                self._on_toggle_wake_word,
                checked=lambda _item: self.listening_active,
            ),
            Item(
                "Speak Replies (TTS)",
                self._on_toggle_tts,
                checked=lambda _item: self.tts_enabled,
            ),
            pystray.Menu.SEPARATOR,
            Item("Quit PAIMON", self._on_quit),
        )

    # ---------------- microphone picker ----------------
    def active_mic_identifier(self):
        """Currently selected input device id (None = system default)."""
        return self.voice.device

    def list_microphones(self) -> list[dict]:
        """Input devices for the picker; safe when audio backend is unavailable."""
        try:
            return self.voice.list_input_devices()
        except Exception:
            return []

    def _microphone_menu(self) -> pystray.Menu:
        """Submenu: 'System default' + every input device; checked = currently active."""
        devices = self.list_microphones()
        active_default = self.voice.device is None

        items = [
            Item(
                "System default",
                self._on_select_mic("default"),
                checked=lambda _item: active_default,
            ),
            pystray.Menu.SEPARATOR,
        ]
        if not devices:
            items.append(Item("(no microphones found)", None, enabled=False))
        for d in devices:
            dev_id = d["id"]
            label = f"[{dev_id}] {d['name']} ({d.get('api', '')})".strip()
            items.append(
                Item(
                    label,
                    self._on_select_mic(dev_id),
                    checked=lambda _item, dev_id=dev_id: self.voice.device == dev_id,
                )
            )
        items.append(pystray.Menu.SEPARATOR)
        items.append(Item("Refresh microphones", self._on_refresh_mics))
        return pystray.Menu(*items)

    def _on_select_mic(self, identifier):
        def handler(_icon=None, _item=None):
            self.select_microphone(identifier)
        return handler

    def select_microphone(self, identifier) -> tuple[bool, str]:
        """Select + persist a mic (shared with wake word + voice commands)."""
        try:
            ok, msg = self.voice.set_device(identifier)  # persists to data/voice_device.json
        except Exception as e:  # noqa: BLE001
            ok, msg = False, f"Could not select microphone: {e}"
        # Notify both UIs + rebuild menu checkmarks + sync dropdown selection.
        self.chat_window.post_status(self._idle_status_text())
        self.chat_window.post_system_message(msg)
        self.chat_window.refresh_microphones()
        self.chat_window.set_active_mic(self.voice.device)
        try:
            self.icon.update_menu()
        except Exception:
            pass
        return ok, msg

    def _on_refresh_mics(self, _icon=None, _item=None) -> None:
        try:
            self.icon.menu = self._build_menu()
            self.icon.update_menu()
        except Exception:
            pass
        self.chat_window.refresh_microphones()

    def _handle_clear_history(self) -> None:
        with self.history_lock:
            self.history.clear()

    def _handle_text_submit(self, user_input: str) -> None:
        self.chat_window.post_busy(True)
        self.chat_window.post_status("Thinking...")
        stream_started = {"value": False}

        def status_callback(status: str) -> None:
            self.chat_window.post_status(status)
            self.chat_window.post_system_message(status)

        def stream_callback(chunk: str) -> None:
            stream_started["value"] = True
            self.chat_window.post_stream_chunk(chunk)

        try:
            with self.history_lock:
                self.history.append({"role": "user", "content": user_input})
                snapshot = list(self.history)

            response = self.orchestrator.execute_turn(
                snapshot,
                status_callback=status_callback,
                stream_callback=stream_callback,
            )

            if not response and not stream_started["value"]:
                with self.history_lock:
                    if self.history and self.history[-1].get("content") == user_input:
                        self.history.pop()
                self.chat_window.post_assistant_message("Error: Model returned an empty response.", is_error=True)
            elif response.startswith("Error:"):
                with self.history_lock:
                    if self.history and self.history[-1].get("content") == user_input:
                        self.history.pop()
                self.chat_window.post_assistant_message(response, is_error=True)
            else:
                with self.history_lock:
                    self.history.append({"role": "assistant", "content": response})
                    if len(self.history) > config.HISTORY_MESSAGES:
                        del self.history[: -config.HISTORY_MESSAGES]

                if stream_started["value"]:
                    self.chat_window.post_stream_end()
                else:
                    self.chat_window.post_assistant_message(response, is_error=False)

                if self.tts_enabled:
                    self.tts.speak_async(response)
        except Exception as e:  # noqa: BLE001
            with self.history_lock:
                if self.history and self.history[-1].get("content") == user_input:
                    self.history.pop()
            self.chat_window.post_assistant_message(f"Error: {e}", is_error=True)
        finally:
            self.chat_window.post_busy(False)
            self.chat_window.post_status(self._idle_status_text())

    def _idle_status_text(self) -> str:
        mode = f"Listening ('{config.WAKE_PHRASE}')" if self.listening_active else "Ready"
        return f"{mode} • {self.llm.model}"

    def _handle_voice_button(self) -> None:
        self.chat_window.post_busy(True)
        self.chat_window.post_status("Listening (auto-stop on silence)...")
        self.chat_window.post_system_message("Listening via microphone...")
        try:
            transcript = self.voice.listen_and_transcribe(auto_silence=True)
            if transcript.startswith("Error:"):
                self.chat_window.post_assistant_message(transcript, is_error=True)
                return
            self.chat_window.post_user_message(transcript)
        finally:
            self.chat_window.post_busy(False)
            self.chat_window.post_status(self._idle_status_text())

        self._handle_text_submit(transcript)

    def _on_open_chat(self, _icon=None, _item=None) -> None:
        self.chat_window.show()

    def _on_voice_menu(self, _icon=None, _item=None) -> None:
        self.chat_window.show()
        threading.Thread(target=self._handle_voice_button, daemon=True).start()

    def _on_toggle_tts(self, _icon=None, _item=None) -> None:
        self.tts_enabled = not self.tts_enabled
        state = "enabled" if self.tts_enabled else "disabled"
        self.chat_window.post_system_message(f"Spoken TTS replies {state}.")
        self.icon.update_menu()

    def _on_wake_transcript(self, transcript: str, matched: bool) -> None:
        """Show heard transcript in chat; does NOT open chat or start anything on its own."""
        tag = "wake word detected" if matched else "wake check heard"
        self.chat_window.post_system_message(f"{tag}: \"{transcript}\"")

    def _on_toggle_wake_word(self, _icon=None, _item=None) -> None:
        if self.listening_active:
            self.stop_wake_word()
        else:
            self.start_wake_word()

    def start_wake_word(self) -> None:
        ready, detail = self.voice.check_ready()
        if not ready:
            self.chat_window.show()
            self.chat_window.post_assistant_message(f"Error: {detail}", is_error=True)
            return

        if self.listening_active:
            return

        self._wake_service = WakeWordService(
            llm=self.llm,
            orchestrator=self.orchestrator,
            voice=self.voice,
            tts=self.tts,
            history=self.history,
            history_lock=self.history_lock,
            on_wake=self.chat_window.show,
            on_user_message=self.chat_window.post_user_message,
            on_assistant_message=lambda msg, is_error=False: self.chat_window.post_assistant_message(msg, is_error=is_error),
            on_status=self.chat_window.post_status,
            on_transcript=self._on_wake_transcript,
            announce_startup=False,
        )
        self.listening_active = True
        self.icon.icon = create_tray_icon_image(listening=True)
        self.icon.title = f"{config.PROJECT_NAME} - Listening ('{config.WAKE_PHRASE}')"
        self.icon.update_menu()
        self.chat_window.post_status(self._idle_status_text())
        self.chat_window.post_system_message(f"Wake word listener started ('{config.WAKE_PHRASE}').")

        self._wake_thread = threading.Thread(target=self._run_wake_loop, daemon=True)
        self._wake_thread.start()

    def _run_wake_loop(self) -> None:
        try:
            if self._wake_service:
                self._wake_service.run()
        finally:
            self.listening_active = False
            self.icon.icon = create_tray_icon_image(listening=False)
            self.icon.title = f"{config.PROJECT_NAME} - Ready"
            self.icon.update_menu()
            self.chat_window.post_status(self._idle_status_text())

    def stop_wake_word(self) -> None:
        if self._wake_service:
            self._wake_service.stop()
        self.listening_active = False
        self.icon.icon = create_tray_icon_image(listening=False)
        self.icon.title = f"{config.PROJECT_NAME} - Ready"
        self.icon.update_menu()
        self.chat_window.post_status(self._idle_status_text())
        self.chat_window.post_system_message("Wake word listener paused.")

    def _on_quit(self, _icon=None, _item=None) -> None:
        self.quit()

    def quit(self) -> None:
        self.stop_wake_word()
        try:
            self.icon.stop()
        except Exception:
            pass
        self.chat_window.close()

    def _handle_sigint(self, _signum, _frame) -> None:
        self.chat_window.request_app_quit()

    def run(self) -> None:
        prev_sigint = None
        sigint_installed = False
        try:
            prev_sigint = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, self._handle_sigint)
            sigint_installed = True
        except ValueError:
            pass  # Not on main thread

        self.icon.run_detached()
        if self._start_listening:
            self.start_wake_word()
        try:
            self.chat_window.run_mainloop()
        except KeyboardInterrupt:
            self.quit()
        finally:
            if sigint_installed and prev_sigint is not None:
                signal.signal(signal.SIGINT, prev_sigint)
