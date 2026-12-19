"""
Local wake-word detection for JARVIS (default: "Hey Mikey", configurable).

Design goals:
  • ZERO cost when the feature is off — speech/wake models are imported ONLY
    inside start()/install helpers, never at module load.
  • ZERO latency on the audio path — the microphone callback only ever does a
    cheap, non-blocking queue push (feed()); inference runs in this module's own
    background thread, so the real-time audio thread is never slowed.
  • Fully local & offline — audio fed here never leaves the machine while
    sleeping; once the wake phrase is heard, the assistant wakes and forwards
    the captured utterance so you can speak naturally in one breath.
"""
from __future__ import annotations

from collections import deque
from difflib import SequenceMatcher
import inspect
import queue
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

# Legacy openwakeword model name (kept for backward compatibility if selected)
WAKE_MODEL = "hey_jarvis"
DEFAULT_WAKE_PHRASE = "Hey Mikey"
WHISPER_WAKE_MODEL = "tiny"
# Score in [0,1] for openwakeword fallback.
DEFAULT_THRESHOLD = 0.5
# Mic frames arrive at 16 kHz int16.
SAMPLE_RATE = 16000


def _wake_models_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "config" / "wake_models"


def _configured_phrase() -> str:
    try:
        from memory.config_manager import get_wake_phrase
        return get_wake_phrase()
    except Exception:
        return DEFAULT_WAKE_PHRASE


def _normalize_phrase(text: str) -> str:
    clean = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    clean = re.sub(r"\bhey+\b", "hey", clean)
    clean = re.sub(r"\bheyy+\b", "hey", clean)
    return re.sub(r"\s+", " ", clean).strip()


def _matches_wake_phrase(transcript: str, phrase: str) -> bool:
    """True when `transcript` contains `phrase` (with common phonetic tolerance)."""
    norm_t = _normalize_phrase(transcript)
    norm_p = _normalize_phrase(phrase)
    if not norm_t or not norm_p:
        return False

    if norm_p in norm_t:
        return True

    if norm_p in ("hey mikey", "mikey"):
        return bool(
            re.search(
                r"\b(?:hey+|hay+|hi|he)\s+(?:mikey|mickey|mikie|mikee|maiki|maikey|mikky|miki|my\s+key|mike\s+e|mikeys)\b",
                norm_t,
            )
        )

    words_t = norm_t.split()
    words_p = norm_p.split()
    n = len(words_p)
    if len(words_t) >= n:
        for i in range(len(words_t) - n + 1):
            window = " ".join(words_t[i : i + n])
            if SequenceMatcher(None, window, norm_p).ratio() >= 0.86:
                return True
    return False


def _is_whisper_installed() -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec("faster_whisper") is not None
    except Exception:
        return False


def _is_whisper_model_ready() -> bool:
    if not _is_whisper_installed():
        return False
    try:
        models_dir = _wake_models_dir()
        if models_dir.is_dir() and any(models_dir.rglob("model.bin")):
            return True
        hf_hub = Path.home() / ".cache" / "huggingface" / "hub"
        if hf_hub.is_dir():
            for d in hf_hub.glob(f"models--*faster-whisper-{WHISPER_WAKE_MODEL}*"):
                if any(d.rglob("model.bin")):
                    return True
        return False
    except Exception:
        return False


def _is_openwakeword_installed() -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec("openwakeword") is not None
    except Exception:
        return False


def _is_openwakeword_ready() -> bool:
    if not _is_openwakeword_installed():
        return False
    try:
        import openwakeword
        models_dir = Path(openwakeword.__file__).resolve().parent / "resources" / "models"
        if not models_dir.is_dir():
            return False
        has_wake = (any(models_dir.glob(f"{WAKE_MODEL}*.onnx"))
                    or any(models_dir.glob(f"{WAKE_MODEL}*.tflite")))
        has_mel = (any(models_dir.glob("melspectrogram*.onnx"))
                   or any(models_dir.glob("melspectrogram*.tflite")))
        has_emb = (any(models_dir.glob("embedding_model*.onnx"))
                   or any(models_dir.glob("embedding_model*.tflite")))
        return bool(has_wake and has_mel and has_emb)
    except Exception:
        return False


def is_installed() -> bool:
    """True if a wake-word backend package is importable."""
    return _is_whisper_installed() or _is_openwakeword_installed()


def is_ready(phrase: str | None = None) -> bool:
    """True if the wake-word backend AND its model files are present on disk.

    This is a cheap, DETERMINISTIC file-existence check without constructing a
    model (never blocks the Qt thread).
    """
    target = _normalize_phrase(phrase or _configured_phrase())
    if target == "hey jarvis" and not _is_whisper_installed() and _is_openwakeword_ready():
        return True
    return _is_whisper_model_ready()


def install_and_download(logger: Callable[[str], None] = print,
                         notify: Callable[[str], None] | None = None) -> tuple[bool, str]:
    """
    One-click setup: ensure faster-whisper is installed and cache the local
    tiny speech model under config/wake_models. Returns (ok, message).
    """
    _tell = notify or (lambda _msg: None)
    try:
        if not _is_whisper_installed():
            logger("Wake word: installing faster-whisper (one-time)…")
            _tell("Wake word: installing faster-whisper (one-time)…")
            r = subprocess.run(
                [sys.executable, "-m", "pip", "install", "faster-whisper"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            if r.returncode != 0:
                tail = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or [""]
                return False, f"pip install failed: {tail[0][:160]}"

        logger("Wake word: downloading local wake-word model…")
        _tell("Wake word: downloading local wake-word model…")
        try:
            from faster_whisper import WhisperModel
            models_dir = _wake_models_dir()
            models_dir.mkdir(parents=True, exist_ok=True)
            WhisperModel(
                WHISPER_WAKE_MODEL,
                device="cpu",
                compute_type="int8",
                cpu_threads=2,
                download_root=str(models_dir),
            )
        except Exception as e:
            return False, f"model download failed: {e}"

        if not _is_whisper_model_ready():
            return False, "installed, but the wake model could not be loaded."
        logger("Wake word: ready.")
        return True, "Wake word installed and ready."
    except Exception as e:
        return False, f"setup error: {e}"


class WakeWordDetector:
    """
    Runs local wake-phrase detection in a dedicated thread. The mic thread calls
    feed() with raw int16 frames; detections invoke on_detect(...) from this thread.
    """

    def __init__(self, on_detect: Callable[..., None],
                 threshold: float = DEFAULT_THRESHOLD,
                 logger: Callable[[str], None] = print,
                 notify: Callable[[str], None] | None = None,
                 phrase: str | None = None):
        self._on_detect = on_detect
        self._threshold = threshold
        self._logger    = logger
        self._notify    = notify or (lambda _msg: None)
        self._phrase    = (phrase or _configured_phrase()).strip() or DEFAULT_WAKE_PHRASE
        self._queue: queue.Queue = queue.Queue(maxsize=60)
        self._thread: threading.Thread | None = None
        self._running = False
        self._model = None
        self._backend = "whisper"
        self._ready = False
        self._reset_pending = False

        # Detect whether on_detect accepts (audio_bytes, ended_with_silence) or 0 args
        try:
            sig = inspect.signature(on_detect)
            params = [
                p for p in sig.parameters.values()
                if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)
            ]
            self._accepts_audio = any(p.kind == p.VAR_POSITIONAL for p in params) or len(params) >= 2
        except Exception:
            self._accepts_audio = False

    def start(self) -> bool:
        """Load the model and spawn the inference thread. Returns True on success."""
        if self._running:
            return True

        norm = _normalize_phrase(self._phrase)
        if norm == "hey jarvis" and not _is_whisper_installed() and _is_openwakeword_ready():
            try:
                from openwakeword.model import Model
                self._model = Model(wakeword_models=[WAKE_MODEL], inference_framework="onnx")
                self._backend = "openwakeword"
            except Exception as e:
                self._logger(f"Wake word: could not load openwakeword — {e}")
                self._notify("Wake word unavailable — use the WAKE NOW button.")
                self._model = None
                return False
        else:
            try:
                import os
                os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
                from faster_whisper import WhisperModel
                models_dir = _wake_models_dir()
                models_dir.mkdir(parents=True, exist_ok=True)
                self._model = WhisperModel(
                    WHISPER_WAKE_MODEL,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=2,
                    download_root=str(models_dir),
                )
                self._backend = "whisper"
            except Exception as e:
                self._logger(f"Wake word: could not load model — {e}")
                self._notify("Wake word unavailable — use the WAKE NOW button.")
                self._model = None
                return False

        self._running = True
        self._ready = True
        target = self._loop_openwakeword if self._backend == "openwakeword" else self._loop_whisper
        self._thread = threading.Thread(target=target, daemon=True, name="WakeWordThread")
        self._thread.start()
        self._logger(f"Wake word: listening for '{self._phrase}'.")
        return True

    def stop(self) -> None:
        self._running = False
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        self._model = None
        self._ready = False

    @property
    def ready(self) -> bool:
        return self._ready

    def reset(self) -> None:
        """Forget what was heard so far — call it when the assistant goes to sleep."""
        self._reset_pending = True

    def _reset_model(self) -> None:
        if self._backend == "openwakeword":
            try:
                self._model.reset()
            except Exception:
                pass
        else:
            self._drain()

    def feed(self, frame_int16) -> None:
        """Called from the mic callback (real-time thread). Non-blocking."""
        if not self._running:
            return
        try:
            data = frame_int16[:, 0].copy() if getattr(frame_int16, "ndim", 1) > 1 else frame_int16.copy()
            self._queue.put_nowait(data)
        except queue.Full:
            pass
        except Exception:
            pass

    def _invoke_detect(self, audio_bytes: bytes | None = None, ended_with_silence: bool = True) -> None:
        try:
            if self._accepts_audio:
                self._on_detect(audio_bytes, ended_with_silence)
            else:
                self._on_detect()
        except Exception as e:
            self._logger(f"Wake word: on_detect error — {e}")

    def _loop_whisper(self) -> None:
        import numpy as np

        pre_roll: deque = deque(maxlen=6)      # ~384 ms pre-roll at 1024 samples / 16 kHz
        speech_frames: list = []
        active_speech_frames = 0
        silence_frames = 0
        in_speech = False
        noise_rms = 0.0025

        min_speech_frames = 5                  # ~320 ms minimum utterance
        end_silence_frames = 6                 # ~384 ms silence ends utterance
        max_frames = 30                        # ~1.92 s max window for continuous speech

        while self._running:
            try:
                frame = self._queue.get()
                if frame is None or not self._running:
                    break
                if self._reset_pending:
                    self._reset_pending = False
                    pre_roll.clear()
                    speech_frames.clear()
                    active_speech_frames = 0
                    silence_frames = 0
                    in_speech = False
                    self._drain()
                    continue

                pcm16 = np.asarray(frame, dtype=np.int16).reshape(-1)
                if pcm16.size == 0:
                    continue
                f32 = pcm16.astype(np.float32) / 32768.0
                rms = float(np.sqrt(np.mean(f32 * f32)))

                thresh = max(0.0065, noise_rms * 2.8)
                is_voiced = rms >= thresh

                if not in_speech:
                    if is_voiced:
                        in_speech = True
                        speech_frames = list(pre_roll) + [pcm16]
                        active_speech_frames = 1
                        silence_frames = 0
                    else:
                        pre_roll.append(pcm16)
                        noise_rms = 0.94 * noise_rms + 0.06 * min(rms, 0.03)
                    continue

                speech_frames.append(pcm16)
                if is_voiced:
                    active_speech_frames += 1
                    silence_frames = 0
                else:
                    silence_frames += 1

                ended_by_silence = silence_frames >= end_silence_frames
                hit_max = len(speech_frames) >= max_frames
                if not (ended_by_silence or hit_max):
                    continue

                if active_speech_frames < 3 or len(speech_frames) < min_speech_frames:
                    speech_frames.clear()
                    pre_roll.clear()
                    active_speech_frames = 0
                    silence_frames = 0
                    in_speech = False
                    continue

                clip_i16 = np.concatenate(speech_frames)
                clip_f32 = clip_i16.astype(np.float32) / 32768.0
                segments, _ = self._model.transcribe(
                    clip_f32,
                    language="en",
                    beam_size=1,
                    best_of=1,
                    condition_on_previous_text=False,
                    initial_prompt=f"{self._phrase}.",
                    vad_filter=False,
                )
                transcript = " ".join(
                    s.text for s in segments
                    if getattr(s, "no_speech_prob", 0.0) <= 0.65
                ).strip()
                if transcript:
                    self._logger(f"Wake word heard: {transcript!r}")

                if _matches_wake_phrase(transcript, self._phrase):
                    raw_bytes = clip_i16.tobytes()
                    self._drain()
                    speech_frames.clear()
                    pre_roll.clear()
                    active_speech_frames = 0
                    silence_frames = 0
                    in_speech = False
                    self._invoke_detect(raw_bytes, ended_by_silence)
                    continue

                if hit_max and not ended_by_silence:
                    # Keep ~384 ms tail overlap so a wake phrase spanning the
                    # boundary is not split across two windows.
                    overlap = speech_frames[-6:]
                    speech_frames = list(overlap)
                    active_speech_frames = min(active_speech_frames, 3)
                    silence_frames = 0
                else:
                    speech_frames.clear()
                    pre_roll.clear()
                    active_speech_frames = 0
                    silence_frames = 0
                    in_speech = False
            except Exception as e:
                self._logger(f"Wake word: inference error — {e}")
                speech_frames.clear()
                in_speech = False

    def _loop_openwakeword(self) -> None:
        import numpy as np
        while self._running:
            try:
                frame = self._queue.get()
                if frame is None or not self._running:
                    break
                if self._reset_pending:
                    self._reset_pending = False
                    self._reset_model()
                scores = self._model.predict(np.asarray(frame, dtype=np.int16))
                score = 0.0
                if isinstance(scores, dict):
                    for k, v in scores.items():
                        if "jarvis" in k.lower():
                            score = max(score, float(v))
                    if score == 0.0 and scores:
                        score = max(float(v) for v in scores.values())
                if score >= self._threshold:
                    self._drain()
                    self._reset_model()
                    self._invoke_detect(None, True)
            except Exception as e:
                self._logger(f"Wake word: inference error — {e}")

    def _drain(self) -> None:
        try:
            while True:
                self._queue.get_nowait()
        except Exception:
            pass
