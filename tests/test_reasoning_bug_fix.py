"""
tests/test_reasoning_bug_fix.py — Regression Tests for Reasoning-Leak Fix.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.model_registry import FreeModelRegistry
from core.model_router import FreeModelRouter, extract_final_content
from core.provider_failover import execute_with_failover
from core.stability_engine import get_circuit_registry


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

    # 1. Normal final answer
    ok, txt, r = extract_final_content({"content": "Hi Praveen! How can I help?"})
    check("1.normal_final_answer", ok and txt == "Hi Praveen! How can I help?" and r == "")

    # 2. Reasoning present + valid content -> returns ONLY content
    ok, txt, _ = extract_final_content({"reasoning": "Internal thoughts...", "content": "Clean spoken reply."})
    check("2.reasoning_plus_valid_content", ok and txt == "Clean spoken reply." and "Internal" not in txt)

    # 3. Reasoning present + empty content -> REJECTED
    ok, txt, r = extract_final_content({"reasoning": "Should never leak", "content": ""})
    check("3.reasoning_plus_empty_content", not ok and txt == "" and r == "reasoning_only_no_content")

    # 4. Reasoning-only response (no content key) -> REJECTED
    ok, txt, r = extract_final_content({"reasoning": "Thought dump"})
    check("4.reasoning_only_rejected", not ok and txt == "" and r == "empty_content")

    # 5. Empty response -> REJECTED
    ok, txt, r = extract_final_content({})
    check("5.empty_response_rejected", not ok and txt == "")

    # 6. Whitespace-only response -> REJECTED
    ok, txt, r = extract_final_content({"content": "   \n\t  "})
    check("6.whitespace_only_rejected", not ok and txt == "" and r == "empty_content")

    # 7. Malformed message -> REJECTED
    ok, txt, r = extract_final_content("not a dict")
    check("7.malformed_message_rejected", not ok and r == "malformed_message")

    # 8. Retry with larger token budget recovers from reasoning-only truncation
    reg = FreeModelRegistry()
    reg.load_from_raw([{"id": "nvidia/nemotron-3.5-super-vl:free", "pricing": {"prompt": "0", "completion": "0"}, "context_length": 1000000, "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]}, "supported_parameters": ["tools", "reasoning"]}])
    router = FreeModelRouter(reg, daily_budget=10)
    calls = []
    def _mock_post(*args, **kwargs):
        calls.append(kwargs["json"]["max_tokens"])
        m = MagicMock(status_code=200)
        if len(calls) == 1:
            m.json.return_value = {"choices": [{"finish_reason": "length", "message": {"reasoning": "thinking...", "content": ""}}], "usage": {"total_tokens": 100}}
        else:
            m.json.return_value = {"choices": [{"finish_reason": "stop", "message": {"reasoning": "done thinking", "content": "Hello from retry!"}}], "usage": {"total_tokens": 150}}
        return m
    with patch("core.model_router._get_http_session") as ms, \
         patch("core.model_router._load_openrouter_key", return_value="fake-key"):
        ms.return_value.post.side_effect = _mock_post
        res = router.call_single("nvidia/nemotron-3.5-super-vl:free", [{"role": "user", "content": "hi"}], max_tokens=200)
        check("8.retry_larger_budget_recovers", res["ok"] and res["text"] == "Hello from retry!" and len(calls) == 2 and calls[1] > calls[0], f"calls={calls}, res={res}")

    # 9 & 10. Reasoning-only triggers OpenRouter fallback -> Gemini backup
    get_circuit_registry().reset()
    fo = execute_with_failover(
        [{"role": "user", "content": "hi"}],
        openrouter_fn=lambda m, mid: (False, "", "reasoning_only_no_content"),
        gemini_fn=lambda p: (True, "Clean Gemini backup reply.", ""),
    )
    check("9_10.failover_to_gemini_on_reasoning_only", fo.ok and fo.provider == "gemini" and fo.text == "Clean Gemini backup reply.")

    # 11. Multipart text content block supported cleanly
    ok, txt, _ = extract_final_content({"content": [{"type": "text", "text": "Part A "}, {"type": "text", "text": "Part B"}]})
    check("11.multipart_text_content_ok", ok and txt == "Part A Part B")

    # 12. Real static check: zero `get("reasoning")` fallbacks remain in core/ or providers/
    leak_hits = []
    for sub in ("core", "providers"):
        for p in (ROOT / sub).glob("*.py"):
            body = p.read_text(encoding="utf-8", errors="ignore")
            if 'or msg.get("reasoning")' in body or "or msg.get('reasoning')" in body:
                leak_hits.append(p.name)
    check("12.no_reasoning_fallback_in_codebase", len(leak_hits) == 0, str(leak_hits))

    print(f"[SUMMARY] PASSED={passed} FAILED={failed} TOTAL={passed + failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run_tests())
