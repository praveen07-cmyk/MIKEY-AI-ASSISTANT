"""
tests/test_voice_speed.py — Unit + Live SSE TTFT Tests for Voice Speed Optimization.
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.model_registry import FreeModelRegistry
from core.model_router import FreeModelRouter, SentenceBuffer, _get_http_session
from core.voice_latency import VoiceLatencyTracker, VoiceTurnTiming


def run_tests() -> int:
    passed = 0
    failed = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"[PASS] {name}")
        else:
            failed += 1
            print(f"[FAIL] {name}: {detail}")

    # 1. Shared keep-alive session singleton
    check("http.keep_alive_singleton", _get_http_session() is _get_http_session())

    # 2. SentenceBuffer (EN / Tamil / Tanglish / decimal safety)
    sb = SentenceBuffer()
    s1 = sb.push("Hello Praveen! Python 3.5 ")
    s2 = sb.push("is super fast. வணக்கம்! ")
    s3 = sb.push("Enna panreenga?")
    s4 = sb.flush()
    all_s = s1 + s2 + s3 + s4
    check("stream.sentence_buffer_order", all_s == ["Hello Praveen!", "Python 3.5 is super fast.", "வணக்கம்!", "Enna panreenga?"], str(all_s))

    # 3. VoiceLatencyTracker P50/P95
    tr = VoiceLatencyTracker()
    for v in (100, 200, 300, 400, 1000):
        tr.record(VoiceTurnTiming(turn_id=f"t{v}", llm_ttft_ms=float(v), llm_total_ms=float(v * 2)))
    sm = tr.summary()
    check("latency.tracker_p50_p95", sm["count"] == 5 and sm["llm_ttft_ms"]["p50"] == 300.0 and sm["llm_ttft_ms"]["p95"] == 1000.0, str(sm))

    # 4. SSE stream_single strictly ignores delta.reasoning & honors cancel_event
    reg = FreeModelRegistry()
    reg.load_from_raw([{"id": "nvidia/nemotron-3.5-super-vl:free", "pricing": {"prompt": "0", "completion": "0"}, "context_length": 1000000, "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]}, "supported_parameters": ["tools", "reasoning"]}])
    router = FreeModelRouter(reg, daily_budget=10)

    sse_lines = [
        'data: ' + json.dumps({"choices": [{"delta": {"reasoning": "SECRET THOUGHT"}}]}),
        'data: ' + json.dumps({"choices": [{"delta": {"content": "Hello "}}]}),
        'data: ' + json.dumps({"choices": [{"delta": {"content": "Praveen!"}}]}),
        'data: [DONE]',
    ]
    mock_resp = MagicMock(status_code=200)
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False
    mock_resp.iter_lines.return_value = iter(sse_lines)
    with patch("core.model_router._get_http_session") as ms, \
         patch("core.model_router._load_openrouter_key", return_value="fake"):
        ms.return_value.post.return_value = mock_resp
        evs = list(router.stream_single("nvidia/nemotron-3.5-super-vl:free", [{"role": "user", "content": "hi"}]))
    done_ev = [e for e in evs if e["type"] == "done"][-1]
    check("stream.ignores_reasoning_preserves_order", done_ev["text"] == "Hello Praveen!" and "SECRET" not in done_ev["text"], str(evs))

    # 5. Immediate barge-in cancellation
    cancel = threading.Event()
    cancel.set()
    mock_resp.iter_lines.return_value = iter(sse_lines)
    with patch("core.model_router._get_http_session") as ms, \
         patch("core.model_router._load_openrouter_key", return_value="fake"):
        ms.return_value.post.return_value = mock_resp
        evs_c = list(router.stream_single("nvidia/nemotron-3.5-super-vl:free", [{"role": "user", "content": "hi"}], cancel_event=cancel))
    check("stream.barge_in_cancels_immediately", any(e.get("interrupted") for e in evs_c) and not any(e["type"] == "chunk" for e in evs_c), str(evs_c))

    # 6. Paid model blocked from streaming
    evs_p = list(router.stream_single("openai/gpt-4o", [{"role": "user", "content": "hi"}]))
    check("stream.blocks_paid_model", evs_p[0]["type"] == "error" and "BLOCKED" in evs_p[0]["error"])

    print(f"[SUMMARY] PASSED={passed} FAILED={failed} TOTAL={passed + failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run_tests())
