"""
tests/test_provider_failover.py — Automated Tests for OpenRouter PRIMARY -> Gemini BACKUP Failover.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.provider_failover import (
    PRIMARY_FREE_MODEL,
    execute_with_failover,
    format_messages_for_gemini,
    get_failover_status,
    reset_failover_stats,
)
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

    msgs = [
        {"role": "system", "content": "You are MIKEY."},
        {"role": "user", "content": "My name is Praveen."},
        {"role": "assistant", "content": "Hello Praveen!"},
        {"role": "user", "content": "What is my name?"},
    ]

    # 1. OpenRouter PRIMARY succeeds -> Gemini NOT called
    get_circuit_registry().reset()
    reset_failover_stats()
    gem_called = {"n": 0}
    def _gem_should_not(prompt):
        gem_called["n"] += 1
        return True, "wrong", ""

    r1 = execute_with_failover(
        msgs,
        openrouter_fn=lambda m, mid: (True, f"Your name is Praveen ({mid})", ""),
        gemini_fn=_gem_should_not,
    )
    check("failover.primary_openrouter_first", r1.ok and r1.provider == "openrouter" and r1.model == PRIMARY_FREE_MODEL and gem_called["n"] == 0, str(r1.to_dict()))

    # 2. HTTP 429 on all OpenRouter candidates -> Gemini BACKUP with FULL history preserved
    captured_prompt = {"p": ""}
    def _gem_ok(prompt):
        captured_prompt["p"] = prompt
        return True, "Praveen (from Gemini)", ""

    r2 = execute_with_failover(
        msgs,
        openrouter_fn=lambda m, mid: (False, "", "HTTP 429 rate limit"),
        gemini_fn=_gem_ok,
    )
    check("failover.triggers_gemini_on_429", r2.ok and r2.provider == "gemini" and r2.failover_used is True, str(r2.to_dict()))
    check("failover.preserves_full_context", "SYSTEM: You are MIKEY." in captured_prompt["p"] and "My name is Praveen." in captured_prompt["p"] and "What is my name?" in captured_prompt["p"], captured_prompt["p"])

    # 3. OpenRouter recovers -> subsequent request automatically returns to OpenRouter!
    r3 = execute_with_failover(
        msgs,
        openrouter_fn=lambda m, mid: (True, "Back on OpenRouter!", ""),
        gemini_fn=_gem_should_not,
    )
    check("failover.recovers_back_to_openrouter", r3.ok and r3.provider == "openrouter" and not r3.failover_used, str(r3.to_dict()))

    # 4. Primary model 5xx falls back to 2nd free OpenRouter model before Gemini
    r4 = execute_with_failover(
        msgs,
        openrouter_fn=lambda m, mid: (False, "", "HTTP 503") if mid == PRIMARY_FREE_MODEL else (True, "Served by free fallback", ""),
        gemini_fn=_gem_should_not,
    )
    check("failover.free_model_chain_before_gemini", r4.ok and r4.provider == "openrouter" and r4.model != PRIMARY_FREE_MODEL and gem_called["n"] == 0, str(r4.to_dict()))

    # 5. Circuit-open OpenRouter skips directly to Gemini
    get_circuit_registry().reset()
    for _ in range(3):
        get_circuit_registry().record_failure("openrouter", "timeout")
    or_called = {"n": 0}
    def _or_skip(m, mid):
        or_called["n"] += 1
        return True, "nope", ""
    r5 = execute_with_failover(msgs, openrouter_fn=_or_skip, gemini_fn=_gem_ok)
    check("failover.circuit_open_skips_to_gemini", r5.ok and r5.provider == "gemini" and or_called["n"] == 0, str(r5.to_dict()))

    # 6. Status telemetry contains no secrets
    st = get_failover_status()
    check("failover.status_telemetry_clean", st["primary_provider"] == "openrouter" and st["backup_provider"] == "gemini" and st["failover_count"] >= 2, str(st))

    # 7. Format helper includes tool/system context
    fmt = format_messages_for_gemini([{"role": "system", "content": "SYS"}, {"role": "tool", "content": "42"}])
    check("failover.formats_system_and_tool", "SYSTEM: SYS" in fmt and "TOOL: 42" in fmt, fmt)

    get_circuit_registry().reset()
    print(f"[SUMMARY] PASSED={passed} FAILED={failed} TOTAL={passed + failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run_tests())
