"""Voice layer: push-to-talk recording -> speech-to-text, and spoken replies.

Speech-to-text (Phase 4), merged from the Claude + Antigravity lineages:
  * Groq Whisper (cloud, free tier)  OR  faster-whisper (fully offline local)
  * any OpenAI-compatible /audio/transcriptions endpoint via STT_BASE_URL
Text-to-speech:
  * pyttsx3, falling back to Windows' built-in System.Speech via PowerShell
    (needs no Python packages at all).

Heavy / hardware imports are lazy so the text-only console never needs them.
Run `python -m core.voice` to list microphones and voices.

Provides both a functional API (`listen`, `speak`, `transcribe`) and the
`VoiceInput` class (mic selection, silence detection, readiness checks).
"""
from __future__ import annotations

import importlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import wave
from array import array
from collections import deque
from math import sqrt
from pathlib import Path

from . import config

SAMPLE_RATE = config.VOICE_SAMPLE_RATE
MIN_SECONDS = 0.3

_URL = re.compile(r"https?://\S+")


def _need(module: str, pip_name: str | None = None):
    """Import a module or raise an error naming the exact interpreter to install into."""
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        raise RuntimeError(
            f"'{module}' is not installed for the Python running PAIMON ({sys.executable}). "
            f'Install it with:  "{sys.executable}" -m pip install {pip_name or module}'
        ) from exc
    except OSError as exc:  # e.g. sounddevice installed but its audio library failed to load
        raise RuntimeError(f"'{module}' is installed but failed to load: {exc}") from exc


try:  # pragma: no cover - depends on host audio
    import sounddevice as sd
except Exception:  # noqa: BLE001 - no audio hardware/library; voice features degrade gracefully
    sd = None


# ---------- pure helpers ----------
def pcm_to_wav(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    """Wrap raw 16-bit mono PCM in a WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def pcm_stats(raw_chunk: bytes) -> tuple[float, int]:
    """Return (rms, peak) amplitude of a 16-bit signed little-endian PCM chunk."""
    if not raw_chunk:
        return 0.0, 0
    samples = array("h")
    samples.frombytes(raw_chunk)
    if not samples:
        return 0.0, 0
    peak = max(abs(s) for s in samples)
    rms = sqrt(sum(s * s for s in samples) / len(samples))
    return rms, peak


def clean_for_speech(text: str, max_chars: int | None = None) -> str:
    """Strip things that sound awful read aloud (URLs, markdown) and cap the length."""
    text = _URL.sub("", text)
    text = re.sub(r"[`*#>]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if max_chars and len(text) > max_chars:
        cut = text[:max_chars]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        text = (cut[: end + 1] if end > max_chars * 0.5 else cut).strip()
        text += " The rest is on screen."
    return text


def stt_backend() -> str:
    choice = config.STT_BACKEND.strip().lower()
    if choice == "auto":
        return "groq" if config.STT_API_KEY else "local"
    return choice


def stt_ready() -> bool:
    """Can speech-to-text run at all right now (without network calls)?"""
    backend = stt_backend()
    if backend == "groq":
        return bool(config.STT_API_KEY)
    if backend == "local":
        return importlib.util.find_spec("faster_whisper") is not None
    return False


# ---------- persistent microphone selection ----------
# Selected input device is remembered across sessions AND shared between console,
# tray, detached UI, and wake-word modes. Stored under data/, NOT in .env.
_VOICE_DEVICE_FILE = "voice_device.json"


def _voice_device_path() -> Path:
    return config.DATA_DIR / _VOICE_DEVICE_FILE


def load_persisted_device() -> dict | None:
    """Return the last-selected input device record, or None."""
    try:
        data = json.loads(_voice_device_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (FileNotFoundError, ValueError, OSError):
        return None


def _save_persisted_device(record: dict) -> None:
    try:
        path = _voice_device_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass  # remembering the device must never break voice


def _clear_persisted_device() -> None:
    try:
        _voice_device_path().unlink()
    except (FileNotFoundError, OSError):
        pass


def _persisted_device_identifier() -> str | None:
    """Best identifier to re-resolve the saved device: NAME first (ids shift), then id."""
    rec = load_persisted_device()
    if not rec:
        return None
    name = rec.get("name")
    if name:
        return str(name)
    dev_id = rec.get("id")
    return str(dev_id) if dev_id is not None else None


# ---------- speech in ----------
def record_until_enter(device=None) -> bytes:
    """Record until Enter is pressed. WAV bytes (b'' if too short).

    `device` = sounddevice input id or name; None = system default. Standalone
    callers get the persisted selection if `device` is not passed explicitly.
    """
    sd_ = _need("sounddevice")
    if device is None:
        device = _persisted_device_identifier()
    chunks: list[bytes] = []

    def callback(indata, frames, time_info, status):
        chunks.append(bytes(indata))

    with sd_.RawInputStream(device=device, samplerate=SAMPLE_RATE, channels=1, dtype="int16", callback=callback):
        input("  Recording... press Enter to stop ")

    pcm = b"".join(chunks)
    if len(pcm) < SAMPLE_RATE * 2 * MIN_SECONDS:
        return b""
    return pcm_to_wav(pcm)


def _stt_client():
    from openai import OpenAI

    return OpenAI(base_url=config.STT_BASE_URL, api_key=config.STT_API_KEY)


def _extract_speech_text(result, max_no_speech_prob: float = 0.75) -> str:
    """Extract spoken text from a transcription result, filtering likely non-speech segments."""
    if result is None:
        return ""
    if isinstance(result, str):
        return result.strip()

    segments = result.get("segments") if isinstance(result, dict) else getattr(result, "segments", None)
    if segments is not None:
        kept: list[str] = []
        for seg in segments:
            if isinstance(seg, dict):
                prob = seg.get("no_speech_prob", 0.0)
                seg_text = seg.get("text", "")
            else:
                prob = getattr(seg, "no_speech_prob", 0.0)
                seg_text = getattr(seg, "text", "")
            if prob is None:
                prob = 0.0
            if float(prob) <= max_no_speech_prob:
                cleaned = (seg_text or "").strip()
                if cleaned:
                    kept.append(cleaned)
        return " ".join(kept).strip()

    text = result.get("text", "") if isinstance(result, dict) else getattr(result, "text", "")
    return (text or "").strip()


def transcribe_groq(wav: bytes) -> str:
    if not config.STT_API_KEY:
        raise RuntimeError(
            "No Groq key. Set GROQ_API_KEY in .env (free at console.groq.com, starts with gsk_), "
            "or set STT_BACKEND=local to use offline Whisper."
        )
    kwargs = {
        "model": config.STT_MODEL,
        "file": ("speech.wav", wav, "audio/wav"),
        "response_format": "verbose_json",
    }
    language = config.VOICE_LANGUAGE or config.STT_LANGUAGE
    if language:
        kwargs["language"] = language
    if config.VOICE_PROMPT:
        kwargs["prompt"] = config.VOICE_PROMPT
    result = _stt_client().audio.transcriptions.create(**kwargs)
    return _extract_speech_text(result, VoiceInput.MAX_NO_SPEECH_PROB)


_local_model = None


def _load_local_model():
    global _local_model
    if _local_model is None:
        fw = _need("faster_whisper", "faster-whisper")
        model_name = config.LOCAL_WHISPER_MODEL
        kwargs = {"device": config.LOCAL_WHISPER_DEVICE, "compute_type": config.LOCAL_WHISPER_COMPUTE}
        if config.LOCAL_WHISPER_DIR:
            kwargs["download_root"] = config.LOCAL_WHISPER_DIR

        # Cached model dir in use (HF cache or LOCAL_WHISPER_DIR); don't hit network.
        cache_root = kwargs.get("download_root") or None
        already = _model_cached(cache_root, model_name)

        if not already:
            print(f"  Loading local Whisper '{model_name}' (first use downloads the model once)...")
        else:
            print(f"  Loading local Whisper '{model_name}' from cache...")

        # Offline-first: reuse local cache, NO re-download / network re-check on fresh runs.
        # Fall back to a normal (downloading) load only if it isn't cached yet.
        try:
            _local_model = fw.WhisperModel(model_name, local_files_only=True, **kwargs)
        except Exception:
            _local_model = fw.WhisperModel(model_name, local_files_only=False, **kwargs)
    return _local_model


def _model_cached(download_root, model_name: str) -> bool:
    """Heuristic: is a faster-whisper model already present locally?"""
    if os.path.isdir(model_name):  # user pointed LOCAL_WHISPER_MODEL at a local model dir
        return True
    roots = []
    if download_root:
        roots.append(Path(download_root))
    # HuggingFace hub cache locations
    hf_home = os.environ.get("HF_HOME") or os.path.join(os.path.expanduser("~"), ".cache", "huggingface")
    roots.append(Path(hf_home) / "hub")
    roots.append(Path(os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~") + "/.cache")) / "huggingface" / "hub")
    slug = "models--Systran--faster-whisper-" + model_name.replace("/", "--")
    for root in roots:
        if not root.exists():
            continue
        if (root / slug).exists():
            return True
        try:
            for child in root.iterdir():
                if child.name.lower().startswith("models--") and model_name.lower() in child.name.lower():
                    return True
        except OSError:
            continue
    return False


def _wav_to_float32(wav: bytes, target_rate: int = 16000):
    """Decode a PCM WAV (any width, mono/stereo) to 16 kHz mono float32 numpy.

    We generate these WAVs ourselves; decoding them here lets us hand
    faster-whisper a ready `np.ndarray` so it never touches PyAV. This avoids
    PyAV `av.open(..., metadata_errors=...)` version mismatches between
    faster-whisper and the installed `av` package.
    """
    import numpy as np

    with wave.open(io.BytesIO(wav), "rb") as w:
        n_channels = w.getnchannels()
        sampwidth = w.getsampwidth()
        rate = w.getframerate()
        raw = w.readframes(w.getnframes())

    if sampwidth == 2:
        audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sampwidth == 4:
        audio = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif sampwidth == 1:
        audio = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sampwidth == 3:  # 24-bit PCM
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        vals = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        vals = np.where(vals >= 1 << 23, vals - (1 << 24), vals)
        audio = vals.astype(np.float32) / 8388608.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth}")

    if n_channels > 1:  # downmix to mono
        audio = audio.reshape(-1, n_channels).mean(axis=1)

    if rate != target_rate and audio.size:  # simple linear resample
        new_len = int(round(audio.size * target_rate / rate))
        audio = np.interp(
            np.linspace(0, audio.size, new_len, endpoint=False),
            np.arange(audio.size),
            audio,
        ).astype(np.float32)

    return np.ascontiguousarray(audio, dtype=np.float32)


def transcribe_local(wav: bytes) -> str:
    model = _load_local_model()
    language = config.VOICE_LANGUAGE or config.STT_LANGUAGE or None
    kwargs = {"language": language, "beam_size": 1, "vad_filter": True}
    if config.VOICE_PROMPT:
        kwargs["initial_prompt"] = config.VOICE_PROMPT

    # Preferred: hand faster-whisper a ready float32 array -> no PyAV/av.open call.
    try:
        audio = _wav_to_float32(wav)
    except Exception:
        audio = None

    if audio is not None:
        segments, _info = model.transcribe(audio, **kwargs)
    else:
        # Fallback: let faster-whisper decode via PyAV (needs a compatible `av`).
        segments, _info = model.transcribe(io.BytesIO(wav), **kwargs)

    kept = [
        seg.text.strip()
        for seg in segments
        if (getattr(seg, "no_speech_prob", 0.0) or 0.0) <= VoiceInput.MAX_NO_SPEECH_PROB
        and (seg.text or "").strip()
    ]
    return " ".join(kept).strip()


def transcribe(wav: bytes) -> str:
    backend = stt_backend()
    if backend == "groq":
        return transcribe_groq(wav)
    if backend == "local":
        return transcribe_local(wav)
    raise RuntimeError(f"Unknown STT_BACKEND '{config.STT_BACKEND}'. Use auto, groq or local.")


def listen() -> str:
    """Push-to-talk: record, transcribe, return the text ('' if nothing was heard)."""
    wav = record_until_enter()
    if not wav:
        print("  (didn't catch anything)")
        return ""
    text = transcribe(wav)
    if text:
        print(f"  heard: {text}")
    return text


# ---------- speech out ----------
# Spoken text, voice and rate travel in environment variables, never inside the
# script string, so nothing PAIMON says can be interpreted as PowerShell code.
_PS_SCRIPT = (
    "Add-Type -AssemblyName System.Speech; "
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
    "$s.Rate = [int]$env:PAIMON_RATE; "
    "if ($env:PAIMON_VOICE) { foreach ($v in $s.GetInstalledVoices()) { "
    "if ($v.VoiceInfo.Name -like ('*' + $env:PAIMON_VOICE + '*')) { $s.SelectVoice($v.VoiceInfo.Name); break } } } "
    "$s.Speak($env:PAIMON_TEXT)"
)


def _speak_pyttsx3(text: str) -> None:
    pyttsx3 = _need("pyttsx3")
    engine = pyttsx3.init()  # fresh engine per call avoids a known runAndWait hang
    engine.setProperty("rate", config.TTS_RATE)
    if config.TTS_VOICE:
        for voice in engine.getProperty("voices"):
            if config.TTS_VOICE.lower() in voice.name.lower():
                engine.setProperty("voice", voice.id)
                break
    engine.say(text)
    engine.runAndWait()
    engine.stop()


def _speak_powershell(text: str) -> None:
    if not sys.platform.startswith("win"):
        raise RuntimeError("PowerShell speech only works on Windows.")
    ps_rate = max(-10, min(10, round((config.TTS_RATE - 175) / 12)))  # words/min -> SAPI -10..10
    env = {
        **os.environ,
        "PAIMON_TEXT": text,
        "PAIMON_RATE": str(ps_rate),
        "PAIMON_VOICE": config.TTS_VOICE,
    }
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_SCRIPT],
        env=env,
        check=True,
        timeout=180,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def speak(text: str) -> None:
    spoken = clean_for_speech(text, config.TTS_MAX_CHARS)
    if not spoken:
        return
    backend = config.TTS_BACKEND.strip().lower()
    if backend == "pyttsx3":
        _speak_pyttsx3(spoken)
    elif backend == "powershell":
        _speak_powershell(spoken)
    elif backend == "auto":
        try:
            _speak_pyttsx3(spoken)
        except Exception:
            _speak_powershell(spoken)  # no pyttsx3 (or it failed): use Windows' built-in voices
    else:
        raise RuntimeError(f"Unknown TTS_BACKEND '{config.TTS_BACKEND}'. Use auto, pyttsx3 or powershell.")


# ---------- VoiceInput: rich push-to-talk (Antigravity) ----------
class VoiceInput:
    """Microphone capture + transcription with device selection and silence detection.

    STT dispatch goes through `transcribe()` above, so Groq Whisper AND local
    faster-whisper both work regardless of which recording path is used.
    """

    GROQ_BASE_URL = "https://api.groq.com/openai/v1"
    DEFAULT_SAMPLE_RATE = 16000
    MIN_AUDIO_PEAK = 80
    MIN_AUDIO_RMS = 10.0
    MAX_NO_SPEECH_PROB = 0.75

    def __init__(self):
        self.api_key = config.STT_API_KEY
        if not self.api_key and "groq.com" in config.LLM_BASE_URL.lower():
            self.api_key = config.LLM_API_KEY.strip()

        self.whisper_model = config.STT_MODEL
        self.language = config.VOICE_LANGUAGE or config.STT_LANGUAGE or None
        self.prompt = config.VOICE_PROMPT
        self.sample_rate = config.VOICE_SAMPLE_RATE or self.DEFAULT_SAMPLE_RATE
        self.min_peak = config.VOICE_MIN_PEAK or self.MIN_AUDIO_PEAK

        self.device = None
        # Precedence: a previously saved selection (set via /voice device or
        # VoiceInput.set_device, remembered on disk) > VOICE_DEVICE env > system default.
        _saved = _persisted_device_identifier()
        _chosen = _saved or (config.VOICE_DEVICE or None)
        if _chosen:
            self.set_device(_chosen, persist=False)

        self.client = None
        if self.api_key:
            from openai import OpenAI

            base = config.STT_BASE_URL or self.GROQ_BASE_URL
            self.client = OpenAI(api_key=self.api_key, base_url=base)

    # ----- device management -----
    def list_input_devices(self) -> list[dict]:
        if sd is None:
            return []
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
        default_in = sd.default.device[0] if sd.default.device else None
        result = []
        for idx, dev in enumerate(devices):
            if dev.get("max_input_channels", 0) > 0:
                api_idx = dev.get("hostapi", 0)
                api_name = hostapis[api_idx]["name"] if api_idx < len(hostapis) else "Unknown"
                result.append({
                    "id": idx,
                    "name": dev.get("name", f"Device {idx}"),
                    "api": api_name,
                    "samplerate": int(dev.get("default_samplerate", self.sample_rate)),
                    "is_default": idx == default_in,
                })
        return result

    def get_active_device_info(self) -> tuple[int | None, str]:
        if sd is None:
            return None, "Unavailable"
        try:
            target = self.device
            if target is None:
                default_dev = sd.default.device[0] if sd.default.device else None
                if default_dev is None or default_dev < 0:
                    return None, "System Default"
                target = int(default_dev)
            info = sd.query_devices(target)
            return target, info.get("name", f"Device {target}")
        except Exception:
            return self.device, str(self.device or "System Default")

    def set_device(self, identifier, persist: bool = True) -> tuple[bool, str]:
        """Select input device by id or name substring. Remembers it for future sessions.

        `identifier` 'default'/''/'system' clears selection (back to system default)
        and forgets any saved choice. `persist=False` applies without saving.
        """
        if sd is None:
            return False, "Missing dependency 'sounddevice'."
        ident = str(identifier if identifier is not None else "").strip()
        if not ident or ident.lower() in ("default", "system", "system default"):
            self.device = None
            if persist:
                _clear_persisted_device()
            idx, name = self.get_active_device_info()
            suffix = " (cleared saved selection)" if persist else ""
            return True, f"Using system default input device: [{idx}] {name}{suffix}"

        devices = self.list_input_devices()
        chosen = None
        if ident.isdigit():
            target_id = int(ident)
            for dev in devices:
                if dev["id"] == target_id:
                    chosen = dev
                    break
            if chosen is None:
                return False, f"Input device ID {target_id} not found."
        else:
            needle = ident.lower()
            for dev in devices:
                if needle in dev["name"].lower():
                    chosen = dev
                    break
            if chosen is None:
                return False, f"No input device matching '{identifier}'."

        self.device = chosen["id"]
        if persist:
            _save_persisted_device({
                "id": chosen["id"],
                "name": chosen["name"],
                "api": chosen.get("api"),
            })
        suffix = " (saved for future sessions)" if persist else ""
        return True, f"Switched microphone to [{chosen['id']}] {chosen['name']} ({chosen['api']}){suffix}"

    # ----- readiness -----
    def stt_ready(self) -> bool:
        return stt_ready()

    def check_ready(self) -> tuple[bool, str]:
        """Verify mic availability + STT configuration (no network request)."""
        if sd is None:
            return False, "Missing dependency 'sounddevice'. Run: pip install sounddevice"
        backend = stt_backend()
        if backend == "groq" and not (self.api_key or config.STT_API_KEY):
            return False, "GROQ_API_KEY is not configured in .env. (Or set STT_BACKEND=local.)"
        if backend == "local" and not stt_ready():
            return False, "Local Whisper not installed. Run: pip install faster-whisper"
        try:
            devices = self.list_input_devices()
            if not devices:
                return False, "No microphone input device detected."
        except Exception as e:  # noqa: BLE001
            return False, f"Unable to query audio devices: {e}"
        dev_id, dev_name = self.get_active_device_info()
        return True, f"Ready (mic: [{dev_id}] {dev_name}, STT: {backend}, model: {self.whisper_model})"

    # ----- capture -----
    def test_microphone(self, duration: float = 1.5) -> str:
        if sd is None:
            return "Error: Missing dependency 'sounddevice'."
        dev_id, dev_name = self.get_active_device_info()
        num_frames = int(self.sample_rate * duration)
        try:
            with sd.RawInputStream(device=self.device, samplerate=self.sample_rate, channels=1, dtype="int16") as stream:
                data, _ = stream.read(num_frames)
            rms, peak = pcm_stats(bytes(data))
            verdict = (
                "SILENCE/MUTED - try speaking louder, unmuting, or switching device"
                if peak < self.min_peak and rms < self.MIN_AUDIO_RMS
                else "SIGNAL OK"
            )
            return f"Mic [{dev_id}] '{dev_name}': peak={peak}, rms={rms:.1f} ({verdict})"
        except Exception as e:  # noqa: BLE001
            return f"Error testing microphone [{dev_id}] '{dev_name}': {e}"

    def _frames_to_wav_bytes(self, frames: list) -> io.BytesIO:
        raw_pcm = b"".join(
            chunk if isinstance(chunk, (bytes, bytearray)) else bytes(chunk) for chunk in frames
        )
        rms, peak = pcm_stats(raw_pcm)
        if peak < self.min_peak and rms < self.MIN_AUDIO_RMS:
            dev_id, dev_name = self.get_active_device_info()
            raise ValueError(
                f"Microphone [{dev_id}] '{dev_name}' captured silence "
                f"(peak={peak}, rms={rms:.1f}). Check if your mic is muted or "
                "switch microphones with /voice devices."
            )
        wav_buffer = io.BytesIO()
        with wave.open(wav_buffer, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.sample_rate)
            wf.writeframes(raw_pcm)
        wav_buffer.seek(0)
        wav_buffer.name = "voice_input.wav"
        return wav_buffer

    # kept for compatibility with the original wakeword service
    def _pcm_stats(self, raw_chunk: bytes) -> tuple[float, int]:
        return pcm_stats(raw_chunk)

    def _pcm_rms(self, raw_chunk: bytes) -> float:
        return pcm_stats(raw_chunk)[0]

    def record_until_enter(self, max_seconds: int = 60) -> io.BytesIO:
        if sd is None:
            raise RuntimeError("Missing dependency 'sounddevice'.")
        frames: list[bytes] = []
        stop_event = threading.Event()
        dev_id, dev_name = self.get_active_device_info()

        def audio_callback(indata, frame_count, time_info, status):
            if not stop_event.is_set():
                frames.append(bytes(indata))

        def wait_for_enter():
            try:
                input()
            except EOFError:
                pass
            finally:
                stop_event.set()

        print(f"Listening on [{dev_id}] {dev_name}... Press [Enter] when finished speaking.")
        with sd.RawInputStream(device=self.device, samplerate=self.sample_rate, channels=1, dtype="int16", callback=audio_callback):
            input_thread = threading.Thread(target=wait_for_enter, daemon=True)
            input_thread.start()
            deadline = time.monotonic() + max_seconds
            while not stop_event.is_set() and time.monotonic() < deadline:
                time.sleep(0.05)
            stop_event.set()

        if not frames:
            raise ValueError("No audio captured.")
        total_samples = sum(len(chunk) for chunk in frames) // 2
        if total_samples < int(self.sample_rate * 0.2):
            raise ValueError("Recording too short to transcribe.")
        return self._frames_to_wav_bytes(frames)

    def record_until_silence(
        self,
        silence_duration: float = 1.5,
        max_seconds: int = 30,
        start_timeout: float = 8.0,
        threshold: float = 200.0,
    ) -> io.BytesIO:
        """Record mono 16kHz, stopping automatically after `silence_duration` silence."""
        if sd is None:
            raise RuntimeError("Missing dependency 'sounddevice'.")
        frames: list[bytes] = []
        pre_roll: deque = deque(maxlen=3)
        block_duration = 0.1
        block_size = int(self.sample_rate * block_duration)
        speech_started = False
        silent_elapsed = 0.0
        start_time = time.monotonic()
        dev_id, dev_name = self.get_active_device_info()

        print(f"Listening on [{dev_id}] {dev_name}... Speak now (auto-stops on silence).")
        with sd.RawInputStream(device=self.device, samplerate=self.sample_rate, channels=1, dtype="int16", blocksize=block_size) as stream:
            while True:
                elapsed = time.monotonic() - start_time
                if elapsed >= max_seconds:
                    break
                data, _ = stream.read(block_size)
                raw_chunk = bytes(data)
                rms = self._pcm_rms(raw_chunk)
                if rms >= threshold:
                    if not speech_started:
                        frames.extend(pre_roll)
                        pre_roll.clear()
                    speech_started = True
                    silent_elapsed = 0.0
                    frames.append(raw_chunk)
                elif speech_started:
                    frames.append(raw_chunk)
                    silent_elapsed += block_duration
                    if silent_elapsed >= silence_duration:
                        break
                else:
                    pre_roll.append(raw_chunk)
                    if elapsed >= start_timeout:
                        raise ValueError("No speech detected before timeout.")

        total_samples = sum(len(chunk) for chunk in frames) // 2
        if total_samples < int(self.sample_rate * 0.2):
            raise ValueError("Recording too short to transcribe.")
        return self._frames_to_wav_bytes(frames)

    # ----- transcription -----
    def transcribe_audio(self, wav_buffer) -> str:
        """Transcribe in-memory WAV (BytesIO or bytes); returns text or 'Error: ...'."""
        if isinstance(wav_buffer, (bytes, bytearray)):
            wav = bytes(wav_buffer)
        else:
            pos = wav_buffer.tell() if hasattr(wav_buffer, "tell") else None
            wav = wav_buffer.getvalue()
            if pos is not None:
                try:
                    wav_buffer.seek(pos)
                except Exception:
                    pass
        try:
            text = transcribe(wav)
            if not text:
                return "Error: No clear speech detected in audio."
            return text
        except Exception as e:  # noqa: BLE001
            return f"Error: Transcription failed: {e}"

    def listen_and_transcribe(self, auto_silence: bool = False) -> str:
        """Record + transcribe; returns text or an 'Error: ...' string."""
        ready, detail = self.check_ready()
        if not ready:
            return f"Error: {detail}"
        try:
            wav_buffer = self.record_until_silence() if auto_silence else self.record_until_enter()
        except KeyboardInterrupt:
            return "Error: Voice capture cancelled."
        except Exception as e:  # noqa: BLE001
            return f"Error: {e}"
        print(f"[System: Transcribing audio via {stt_backend()}...]")
        return self.transcribe_audio(wav_buffer)


if __name__ == "__main__":
    print(f"Python: {sys.executable}\n")
    try:
        print("Audio devices:")
        print(_need("sounddevice").query_devices())
    except RuntimeError as exc:
        print(f"  {exc}")
    print("\nVoices (pyttsx3):")
    try:
        for v in _need("pyttsx3").init().getProperty("voices"):
            print(f"  - {v.name}")
    except Exception as exc:  # noqa: BLE001
        print(f"  unavailable ({exc}) - the PowerShell fallback uses the same Windows voices.")
    print(f"\nSpeech-to-text backend: {stt_backend()} (ready={stt_ready()})")
