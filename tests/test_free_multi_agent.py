"""
tests/test_free_multi_agent.py — Live & Deterministic Tests for 18-Free-Model Multi-Agent System.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.model_consensus import reach_consensus
from core.model_registry import FreeModelRegistry, is_strictly_free_pricing
from core.model_router import MAX_MODELS_PER_TASK, FreeModelRouter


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

    # 1. Strict zero-price guard
    check("pricing.allows_exact_zero", is_strictly_free_pricing({"prompt": "0", "completion": "0"}))
    check("pricing.blocks_paid", not is_strictly_free_pricing({"prompt": "0.0001", "completion": "0"}))
    check("pricing.blocks_missing", not is_strictly_free_pricing({"prompt": "0"}))
    check("pricing.blocks_none", not is_strictly_free_pricing(None))
    check("pricing.blocks_invalid", not is_strictly_free_pricing({"prompt": "free", "completion": "0"}))

    # 2. Live authenticated catalog refresh (reads real GET /api/v1/models/user)
    reg = FreeModelRegistry()
    rf = reg.refresh_from_api()
    check("live.catalog_refresh_ok", rf["ok"] and rf["free_count"] >= 1, str(rf))
    print(f"[LIVE] free_count={rf.get('free_count')} chat_free_count={rf.get('chat_free_count')} blocked_paid={rf.get('blocked_paid_or_forbidden')}")

    # 3. Paid models & openrouter/auto strictly blocked
    check("security.blocks_openrouter_auto", not reg.is_allowed("openrouter/auto"))
    check("security.blocks_paid_model", not reg.is_allowed("openai/gpt-4o"))

    # 4. Non-chat lyria models excluded from coding role
    coding_ids = [m.model_id for m in reg.models_for_role("coding")]
    check("registry.excludes_non_chat_from_coding", not any("lyria" in cid for cid in coding_ids), str(coding_ids))

    # 5. Complexity routing caps (never calls all 18 models)
    router = FreeModelRouter(reg, daily_budget=5)
    p_simple = router.select_specialists("simple")
    p_med = router.select_specialists("medium")
    p_comp = router.select_specialists("complex")
    p_crit = router.select_specialists("critical")
    check("router.simple_uses_1", len(p_simple) == 1, str(p_simple))
    check("router.medium_uses_2", len(p_med) == 2, str(p_med))
    check("router.complex_capped_4", 2 <= len(p_comp) <= MAX_MODELS_PER_TASK, str(p_comp))
    check("router.critical_capped_4", 2 <= len(p_crit) <= MAX_MODELS_PER_TASK, str(p_crit))

    # 6. Paid model rejected at call time
    bad_call = router.call_single("anthropic/claude-3.5-sonnet", [{"role": "user", "content": "hi"}])
    check("router.blocks_paid_call", not bad_call["ok"] and "BLOCKED" in bad_call["error"], str(bad_call))

    # 7. Evidence-first consensus (1 valid AST answer beats 2 broken syntax answers!)
    outputs = [
        {"model": "m1:free", "role": "coding", "ok": True, "text": "```python\ndef broken(:\n```"},
        {"model": "m2:free", "role": "critic", "ok": True, "text": "```python\ndef broken(:\n```"},
        {"model": "m3:free", "role": "debugging", "ok": True, "text": "```python\ndef add(a, b):\n    return a + b\n```"},
    ]
    cons = reach_consensus("write python add function", outputs)
    check("consensus.evidence_beats_majority", cons.selected_model == "m3:free", str(cons.to_dict()))

    # 8. Parallel & sequential execution using deterministic mock caller
    fake_caller = lambda model_id, messages, max_tokens, timeout: {"ok": True, "text": f"OK from {model_id}", "tokens": 12}
    r_par = router.run_multi_agent("plan feature", complexity="medium", parallel=True, caller=fake_caller)
    check("router.parallel_ok", r_par["ok"] and len(r_par["outputs"]) == 2, str(r_par))
    r_seq = router.run_multi_agent("quick check", complexity="simple", parallel=False, caller=fake_caller)
    check("router.sequential_ok", r_seq["ok"] and len(r_seq["outputs"]) == 1, str(r_seq))

    # 9. Daily budget enforcement
    tight_router = FreeModelRouter(reg, daily_budget=1)
    first = tight_router.call_single("openrouter/free", [{"role": "user", "content": "1"}], caller=fake_caller)
    second = tight_router.call_single("openrouter/free", [{"role": "user", "content": "2"}], caller=fake_caller)
    check("router.daily_budget_enforced", first["ok"] and not second["ok"] and "budget" in second["error"].lower())

    # 10. Real live \$0 API call through FreeModelRouter (nvidia/nemotron-3.5-super-vl:free)
    live_router = FreeModelRouter(reg, daily_budget=5)
    target = "nvidia/nemotron-3.5-super-vl:free"
    if reg.is_allowed(target):
        lr = live_router.call_single(target, [{"role": "user", "content": "Reply with just: OK"}], max_tokens=24, timeout=25)
        check("live.free_model_call_ok", lr["ok"], str(lr))
        print(f"[LIVE_CALL] model={target} ok={lr['ok']} lat_ms={lr.get('latency_ms')} tok={lr.get('tokens')} err={lr.get('error', '')}")
    else:
        print(f"[SKIP] {target} not in current free catalog")

    print(f"[SUMMARY] PASSED={passed} FAILED={failed} TOTAL={passed + failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run_tests())
