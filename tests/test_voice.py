"""Voice-layer tests (pure helpers + backend selection; no audio hardware needed)."""
import io
import sys
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import config, voice  # noqa: E402


class Patch:
    def __init__(self, obj, **attrs):
        self.obj, self.attrs, self.old = obj, attrs, {}

    def __enter__(self):
        for k, v in self.attrs.items():
            self.old[k] = getattr(self.obj, k)
            setattr(self.obj, k, v)

    def __exit__(self, *exc):
        for k, v in self.old.items():
            setattr(self.obj, k, v)


class HelperTests(unittest.TestCase):
    def test_pcm_to_wav_roundtrip(self):
        pcm = b"\x01\x00" * 1600
        with wave.open(io.BytesIO(voice.pcm_to_wav(pcm)), "rb") as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, config.VOICE_SAMPLE_RATE))
            self.assertEqual(w.readframes(w.getnframes()), pcm)

    def test_pcm_stats(self):
        rms, peak = voice.pcm_stats(b"\x01\x00\xff\x7f")
        self.assertEqual(peak, 32767)
        self.assertGreater(rms, 0)
        self.assertEqual(voice.pcm_stats(b""), (0.0, 0))

    def test_clean_strips_urls_and_markdown(self):
        out = voice.clean_for_speech("**Bold** see https://example.com/x and `code` # head")
        self.assertNotIn("http", out)
        for ch in "*`#":
            self.assertNotIn(ch, out)

    def test_clean_truncates_at_sentence(self):
        out = voice.clean_for_speech("First sentence. " + "word " * 100, max_chars=40)
        self.assertTrue(out.startswith("First sentence."))
        self.assertTrue(out.endswith("The rest is on screen."))

    def test_clean_short_text_untouched(self):
        self.assertEqual(voice.clean_for_speech("Hello there.", 600), "Hello there.")

    def test_missing_dependency_names_the_interpreter(self):
        with self.assertRaises(RuntimeError) as ctx:
            voice._need("definitely_not_a_real_module_xyz", "some-package")
        self.assertIn(sys.executable, str(ctx.exception))
        self.assertIn("pip install some-package", str(ctx.exception))

    def test_broken_native_library_is_reported_cleanly(self):
        import importlib

        def boom(name):
            raise OSError("PortAudio library not found")

        with Patch(importlib, import_module=boom):
            with self.assertRaises(RuntimeError) as ctx:
                voice._need("sounddevice")
        self.assertIn("failed to load", str(ctx.exception))


class SttTests(unittest.TestCase):
    def test_auto_prefers_groq_when_key_set(self):
        with Patch(config, STT_BACKEND="auto", STT_API_KEY="k"):
            self.assertEqual(voice.stt_backend(), "groq")

    def test_auto_falls_back_to_local_without_key(self):
        with Patch(config, STT_BACKEND="auto", STT_API_KEY=""):
            self.assertEqual(voice.stt_backend(), "local")

    def test_groq_requires_key(self):
        with Patch(config, STT_BACKEND="groq", STT_API_KEY=""):
            with self.assertRaises(RuntimeError):
                voice.transcribe(b"x")

    def test_groq_calls_endpoint(self):
        calls = {}

        def create(**kwargs):
            calls.update(kwargs)
            return SimpleNamespace(text="  hello paimon ")

        fake = SimpleNamespace(audio=SimpleNamespace(transcriptions=SimpleNamespace(create=create)))
        with Patch(
            config,
            STT_BACKEND="groq",
            STT_API_KEY="k",
            STT_LANGUAGE="en",
            VOICE_LANGUAGE="fr",
            VOICE_PROMPT="PAIMON",
        ), Patch(voice, _stt_client=lambda: fake):
            self.assertEqual(voice.transcribe(b"wavbytes"), "hello paimon")
        self.assertEqual(calls["model"], config.STT_MODEL)
        self.assertEqual(calls["file"][0], "speech.wav")
        self.assertEqual(calls["response_format"], "verbose_json")
        self.assertEqual(calls["language"], "fr")
        self.assertEqual(calls["prompt"], "PAIMON")

    def test_groq_filters_high_no_speech_prob_segments(self):
        def create(**kwargs):
            return {
                "text": "hallucinated noise hello paimon",
                "segments": [
                    {"text": " hallucinated noise ", "no_speech_prob": 0.9},
                    {"text": " hello ", "no_speech_prob": 0.2},
                    {"text": " paimon ", "no_speech_prob": 0.75},
                ],
            }

        fake = SimpleNamespace(audio=SimpleNamespace(transcriptions=SimpleNamespace(create=create)))
        with Patch(config, STT_BACKEND="groq", STT_API_KEY="k"), Patch(voice, _stt_client=lambda: fake):
            self.assertEqual(voice.transcribe(b"wavbytes"), "hello paimon")

    def test_local_backend_joins_segments(self):
        class FakeModel:
            def transcribe(self, audio, **kwargs):
                self.kwargs = kwargs
                return [
                    SimpleNamespace(text=" noise ", no_speech_prob=0.85),
                    SimpleNamespace(text=" open ", no_speech_prob=0.1),
                    SimpleNamespace(text=" notepad ", no_speech_prob=0.5),
                ], None

        model = FakeModel()
        with Patch(
            config,
            STT_BACKEND="local",
            STT_LANGUAGE="en",
            VOICE_LANGUAGE="de",
            VOICE_PROMPT="PAIMON",
        ), Patch(voice, _load_local_model=lambda: model):
            self.assertEqual(voice.transcribe(b"wav"), "open notepad")
        self.assertTrue(model.kwargs["vad_filter"])
        self.assertEqual(model.kwargs["language"], "de")
        self.assertEqual(model.kwargs["initial_prompt"], "PAIMON")

    def test_unknown_backend(self):
        with Patch(config, STT_BACKEND="nope"):
            with self.assertRaises(RuntimeError):
                voice.transcribe(b"x")


class TtsTests(unittest.TestCase):
    def test_auto_falls_back_to_powershell_when_pyttsx3_missing(self):
        spoken = []

        def broken(_):
            raise RuntimeError("no pyttsx3")

        with Patch(config, TTS_BACKEND="auto"), Patch(
            voice, _speak_pyttsx3=broken, _speak_powershell=lambda t: spoken.append(t)
        ):
            voice.speak("Hello **world**")
        self.assertEqual(spoken, ["Hello world"])

    def test_explicit_pyttsx3_does_not_fall_back(self):
        def broken(_):
            raise RuntimeError("no pyttsx3")

        with Patch(config, TTS_BACKEND="pyttsx3"), Patch(voice, _speak_pyttsx3=broken):
            with self.assertRaises(RuntimeError):
                voice.speak("hi")

    def test_powershell_script_never_embeds_user_text(self):
        self.assertNotIn("PAIMON_TEXT'", voice._PS_SCRIPT.replace("$env:PAIMON_TEXT", ""))
        self.assertIn("$env:PAIMON_TEXT", voice._PS_SCRIPT)

    def test_check_ready_auto_reports_pyttsx3_when_installed(self):
        from unittest.mock import patch
        from core.tts import TTS

        fake_pyttsx3 = SimpleNamespace()
        with Patch(config, TTS_BACKEND="auto"), patch.dict(sys.modules, {"pyttsx3": fake_pyttsx3}):
            ready, detail = TTS(enabled=True).check_ready()
        self.assertTrue(ready)
        self.assertIn("pyttsx3", detail)
        self.assertNotIn("PowerShell", detail)

    def test_check_ready_auto_falls_back_to_powershell_when_pyttsx3_unavailable(self):
        from unittest.mock import patch
        from core.tts import TTS

        with (
            Patch(config, TTS_BACKEND="auto"),
            patch.dict(sys.modules, {"pyttsx3": None}),
            patch("core.tts.shutil.which", return_value="C:\\Windows\\powershell.exe"),
            patch("core.tts.sys.platform", "win32"),
        ):
            ready, detail = TTS(enabled=True).check_ready()
        self.assertTrue(ready)
        self.assertIn("PowerShell SAPI fallback", detail)


class WakeWordTests(unittest.TestCase):
    def test_wake_patterns(self):
        from core.wakeword import WakeWordService

        svc = WakeWordService.__new__(WakeWordService)
        self.assertEqual(svc._matches_wake_word("Hey PAIMON what time is it"), (True, "what time is it"))
        self.assertEqual(svc._matches_wake_word("hello paimon"), (True, ""))
        self.assertEqual(svc._matches_wake_word("nothing relevant here"), (False, ""))
        self.assertEqual(svc._matches_wake_word(""), (False, ""))

    def test_on_command_receives_managed_worker_result(self):
        from core.wakeword import WakeWordService

        spoken = []
        posted = []
        svc = WakeWordService.__new__(WakeWordService)
        svc.on_user_message = None
        svc.on_assistant_message = lambda msg, is_error=False: posted.append((msg, is_error))
        svc.on_command = lambda _command: {"state": "complete", "message": "finished"}
        svc.tts = type("TTS", (), {"speak": lambda _self, text: spoken.append(text)})()

        svc._process_command("run this")

        self.assertEqual(posted, [("finished", False)])
        self.assertEqual(spoken, ["finished"])

    def test_tray_wake_command_returns_worker_result_instead_of_none(self):
        from ui.tray import PaimonTrayApp

        app = PaimonTrayApp.__new__(PaimonTrayApp)
        app.chat_window = type("Chat", (), {"submit_task": lambda _self, _prompt: {"state": "complete", "message": "done"}})()

        result = app._handle_wake_command("run this")

        self.assertEqual(result, {"state": "complete", "message": "done"})

    def test_wake_listener_skips_empty_and_error_transcripts(self):
        import threading
        from unittest.mock import patch
        from core import wakeword

        seen = []
        transcripts = iter(["   ", "Error: No clear speech detected in audio.", "Hey PAIMON check notes"])
        loud_chunk = b"\x00\x20" * 1600

        class FakeStream:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, _frames):
                return loud_chunk, False

        fake_sd = SimpleNamespace(RawInputStream=lambda **_kwargs: FakeStream())
        svc = wakeword.WakeWordService.__new__(wakeword.WakeWordService)
        svc._stop_event = threading.Event()
        svc.wake_check_duration = 0.1
        svc.wake_energy_threshold = 100.0
        svc.on_transcript = lambda text, matched: seen.append((text, matched))
        svc.voice = SimpleNamespace(
            sample_rate=16000,
            device=None,
            stt_ready=lambda: True,
            _pcm_rms=lambda _chunk: 500.0,
            _frames_to_wav_bytes=lambda _frames: io.BytesIO(b"wav"),
            transcribe_audio=lambda _buf: next(transcripts),
        )

        with patch.object(wakeword, "sd", fake_sd):
            remaining = svc._listen_for_wake_word()

        self.assertEqual(remaining, "check notes")
        self.assertEqual(seen, [("Hey PAIMON check notes", True)])

    def test_standalone_service_loads_and_saves_orchestrator_memory(self):
        import tempfile
        from core.memory import Memory
        from core.wakeword import WakeWordService

        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(data_dir=Path(tmp))
            mem.add("user", "earlier question")
            mem.add("assistant", "earlier answer")

            seen_snapshots = []

            class FakeOrch:
                def __init__(self, memory):
                    self.memory = memory

                def execute_turn(self, snapshot, status_callback=None):
                    seen_snapshots.append(list(snapshot))
                    return "new answer"

            svc = WakeWordService(
                llm=SimpleNamespace(base_url="http://local", model="fake"),
                orchestrator=FakeOrch(mem),
                voice=SimpleNamespace(),
                tts=SimpleNamespace(speak=lambda _text: None),
            )
            self.assertEqual(len(svc.history), 2)

            svc._process_command("new question")

            self.assertEqual(len(seen_snapshots), 1)
            self.assertEqual(
                seen_snapshots[0],
                [
                    {"role": "user", "content": "earlier question"},
                    {"role": "assistant", "content": "earlier answer"},
                    {"role": "user", "content": "new question"},
                ],
            )
            reloaded = Memory(data_dir=Path(tmp))
            self.assertEqual(
                reloaded.messages(),
                [
                    {"role": "user", "content": "earlier question"},
                    {"role": "assistant", "content": "earlier answer"},
                    {"role": "user", "content": "new question"},
                    {"role": "assistant", "content": "new answer"},
                ],
            )

    def test_tray_mic_default_checkmark_is_dynamic_and_select_rebuilds_menu(self):
        from ui.tray import PaimonTrayApp

        app = PaimonTrayApp.__new__(PaimonTrayApp)
        app.listening_active = False
        app.tts_enabled = False
        app.llm = SimpleNamespace(model="fake")

        class FakeVoice:
            def __init__(self):
                self.device = None

            def list_input_devices(self):
                return [{"id": 3, "name": "USB Mic", "api": "WASAPI"}]

            def set_device(self, identifier):
                if str(identifier) == "default":
                    self.device = None
                    return True, "Using default"
                self.device = int(identifier)
                return True, f"Switched to {identifier}"

        app.voice = FakeVoice()
        app.chat_window = SimpleNamespace(
            post_status=lambda _s: None,
            post_system_message=lambda _m: None,
            refresh_microphones=lambda: None,
            set_active_mic=lambda _d: None,
        )

        menu_updates = []
        app.icon = SimpleNamespace(
            menu=None,
            update_menu=lambda: menu_updates.append(app.icon.menu),
        )

        menu = app._microphone_menu()
        default_item = menu.items[0]
        self.assertTrue(default_item.checked)

        ok, _msg = app.select_microphone(3)
        self.assertTrue(ok)
        self.assertEqual(app.voice.device, 3)
        self.assertFalse(default_item.checked)
        self.assertEqual(len(menu_updates), 1)
        self.assertIsNotNone(app.icon.menu)

        rebuilt_menu = app.icon.menu
        mic_submenu_item = next(item for item in rebuilt_menu.items if item.text == "Microphone")
        mic_items = mic_submenu_item.submenu.items
        self.assertFalse(mic_items[0].checked)
        usb_item = next(item for item in mic_items if "USB Mic" in str(item.text))
        self.assertTrue(usb_item.checked)

        app.select_microphone("default")
        self.assertIsNone(app.voice.device)
        self.assertTrue(default_item.checked)


if __name__ == "__main__":
    unittest.main()
