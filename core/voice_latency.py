"""
core/voice_latency.py — Structured Per-Stage Voice Pipeline Latency Tracker.

Pure-stdlib, thread-safe, zero-secret timing telemetry using `time.perf_counter()`.
Never records API keys, prompts, user transcripts, or internal model reasoning.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any

_MAX_SAMPLES = 60


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, math.ceil((p / 100.0) * len(s)) - 1))
    return round(s[idx], 1)


@dataclass
class VoiceTurnTiming:
    turn_id: str
    provider: str = ""
    model: str = ""
    vad_ms: float = 0.0
    stt_ms: float = 0.0
    llm_ttft_ms: float = 0.0
    llm_total_ms: float = 0.0
    validate_ms: float = 0.0
    tts_first_audio_ms: float = 0.0
    total_first_audio_ms: float = 0.0
    total_ms: float = 0.0
    interrupted: bool = False
    ts: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class VoiceLatencyTracker:
    def __init__(self, maxlen: int = _MAX_SAMPLES) -> None:
        self._lock = threading.Lock()
        self._samples: deque[VoiceTurnTiming] = deque(maxlen=maxlen)

    def record(self, timing: VoiceTurnTiming) -> None:
        if not timing.ts:
            timing.ts = time.time()
        with self._lock:
            self._samples.append(timing)

    def summary(self) -> dict[str, Any]:
        with self._lock:
            items = list(self._samples)
        if not items:
            return {"count": 0}

        def _stats(attr: str) -> dict[str, float]:
            vals = [float(getattr(x, attr)) for x in items if getattr(x, attr) > 0]
            if not vals:
                return {"p50": 0.0, "p95": 0.0, "avg": 0.0}
            return {
                "p50": _pct(vals, 50.0),
                "p95": _pct(vals, 95.0),
                "avg": round(sum(vals) / len(vals), 1),
            }

        return {
            "count": len(items),
            "interrupted_count": sum(1 for x in items if x.interrupted),
            "stt_ms": _stats("stt_ms"),
            "llm_ttft_ms": _stats("llm_ttft_ms"),
            "llm_total_ms": _stats("llm_total_ms"),
            "validate_ms": _stats("validate_ms"),
            "tts_first_audio_ms": _stats("tts_first_audio_ms"),
            "total_first_audio_ms": _stats("total_first_audio_ms"),
            "total_ms": _stats("total_ms"),
        }


_DEFAULT_TRACKER = VoiceLatencyTracker()


def get_voice_latency_tracker() -> VoiceLatencyTracker:
    return _DEFAULT_TRACKER
