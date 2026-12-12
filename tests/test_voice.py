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
        with Patch(config, STT_BACKEND="groq", STT_API_KEY="k"), Patch(voice, _stt_client=lambda: fake):
            self.assertEqual(voice.transcribe(b"wavbytes"), "hello paimon")
        self.assertEqual(calls["model"], config.STT_MODEL)
        self.assertEqual(calls["file"][0], "speech.wav")

    def test_local_backend_joins_segments(self):
        class FakeModel:
            def transcribe(self, audio, **kwargs):
                self.kwargs = kwargs
                return [SimpleNamespace(text=" open "), SimpleNamespace(text=" notepad ")], None

        model = FakeModel()
        with Patch(config, STT_BACKEND="local"), Patch(voice, _load_local_model=lambda: model):
            self.assertEqual(voice.transcribe(b"wav"), "open notepad")
        self.assertTrue(model.kwargs["vad_filter"])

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


if __name__ == "__main__":
    unittest.main()
