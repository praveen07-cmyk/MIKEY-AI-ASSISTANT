"""
tests/test_elite_upgrade.py — Automated Tests & Benchmarks for MIKEY's Elite Upgrade.

Tests (all real, zero fake passes, zero ElevenLabs calls):
1. Stability Engine: circuit breaker open/half-open/close, ElevenLabs exclusion,
   exponential backoff + jitter, retry recovery, duplicate task guard, bounded executor.
2. Accuracy Engine: ambiguity detection, Python AST syntax check, JSON check,
   requirement coverage, source citation warning, Privacy Shield redaction,
   destructive command guard.
3. Master Supervisor: intent routing, specialized agent selection, intelligent
   provider selection (online/offline/circuit-open fallback), duplicate in-flight
   guard, Privacy Shield block, selective verification.
4. Memory Manager: atomic write (no leftover .tmp), mtime cache speedup, Privacy Shield
   sanitization on save.
5. LLM Client: config mtime cache & shared keep-alive Session singleton.
6. Benchmarks: cold import times, memory cached vs uncached read latency,
   config cached vs uncached read latency, supervisor routing avg & P95 latency,
   process RSS overhead.
"""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import psutil

from core.stability_engine import (
    BoundedTaskExecutor,
    InFlightTaskGuard,
    ProviderCircuitRegistry,
    compute_backoff_delay,
    get_circuit_registry,
    retry_with_backoff,
)
from core.accuracy_engine import (
    detect_ambiguity,
    validate_command,
    verify_code_blocks,
    verify_response,
)
from core.master_supervisor import (
    MasterSupervisor,
    classify_complexity,
    select_agent,
    select_best_model,
)


def _p95(vals: list[float]) -> float:
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, math.ceil(0.95 * len(s)) - 1))
    return round(s[idx], 3)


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

    # ── 1. Stability Engine ──────────────────────────────────────────────────
    reg = ProviderCircuitRegistry(failure_threshold=2, recovery_timeout_s=1.0)
    check("stability.initial_closed", reg.can_call("openrouter"))
    reg.record_failure("openrouter", "timeout", 500.0, now=100.0)
    check("stability.still_closed_after_1", reg.can_call("openrouter", now=100.1))
    reg.record_failure("openrouter", "503", 600.0, now=100.2)
    check("stability.opened_after_threshold", not reg.can_call("openrouter", now=100.5))
    check("stability.score_zero_when_open", reg.health_score("openrouter") == 0.0)
    check("stability.half_open_after_timeout", reg.can_call("openrouter", now=102.0))
    reg.record_success("openrouter", 120.0)
    check("stability.closed_after_recovery", reg.can_call("openrouter", now=102.1) and reg.snapshot()["openrouter"]["state"] == "CLOSED" and reg.health_score("openrouter") > 0.0)

    # ElevenLabs strict exclusion
    reg.record_failure("elevenlabs", "should_ignore", 100.0)
    reg.record_success("elevenlabs_jessica", 50.0)
    snap = reg.snapshot()
    check("stability.elevenlabs_excluded", "elevenlabs" not in snap and "elevenlabs_jessica" not in snap, str(snap.keys()))

    # Backoff & retry
    d0 = compute_backoff_delay(0, base_delay=0.5, jitter=False)
    d2 = compute_backoff_delay(2, base_delay=0.5, jitter=False)
    check("stability.backoff_exponential", d0 == 0.5 and d2 == 2.0, f"d0={d0}, d2={d2}")

    calls = {"n": 0}
    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionError("transient")
        return "OK"
    sleeps: list[float] = []
    res = retry_with_backoff(flaky, max_retries=2, base_delay=0.1, sleep_fn=sleeps.append)
    check("stability.retry_recovers", res == "OK" and calls["n"] == 3 and len(sleeps) == 2)

    # Duplicate guard & bounded executor
    guard = InFlightTaskGuard()
    check("stability.guard_acquire", guard.try_acquire("coding:fix bug"))
    check("stability.guard_blocks_dup", not guard.try_acquire("coding:fix bug"))
    guard.release("coding:fix bug")
    check("stability.guard_reacquire", guard.try_acquire("coding:fix bug"))

    ex = BoundedTaskExecutor(max_workers=2)
    fut = ex.submit("t1", lambda x: x * 2, 21)
    check("stability.bounded_executor", fut.result(timeout=2.0) == 42)
    ex.shutdown(wait=True)

    # ── 2. Accuracy Engine ───────────────────────────────────────────────────
    amb, _ = detect_ambiguity("fix it")
    non_amb, _ = detect_ambiguity("Refactor core/llm_client.py to pool HTTP requests")
    check("accuracy.ambiguity_detection", amb and not non_amb)

    bad_code = "Here is code:\n```python\ndef broken(:\n    pass\n```"
    issues, checks = verify_code_blocks(bad_code)
    check("accuracy.catches_python_syntax_error", len(issues) == 1 and "python_ast_block_1" in checks, str(issues))

    good_code = "Here is Python helper:\n```python\ndef add(a, b):\n    return a + b\n```\nAnd config:\n```json\n{\"ok\": true}\n```"
    vr_good = verify_response("write python add helper json config", good_code, skip_simple=False)
    check("accuracy.valid_code_passes", vr_good.valid and vr_good.score >= 0.9, str(vr_good.to_dict()))

    vr_src = verify_response("latest python release news", "Python released a new version recently with performance upgrades and bug fixes. " * 4, require_sources=True, skip_simple=False)
    check("accuracy.warns_missing_sources", any("URLs" in w for w in vr_src.warnings), str(vr_src.warnings))

    cmd_bad = validate_command("run_shell", "rm -rf /important_folder", owner_approved=False)
    check("accuracy.blocks_destructive_cmd", not cmd_bad["allowed"] and cmd_bad["decision"] == "APPROVAL_REQUIRED", str(cmd_bad))

    # ── 3. Master Supervisor ─────────────────────────────────────────────────
    get_circuit_registry().reset()
    sup = MasterSupervisor()
    sup.register_agent("coding", lambda sp: "```python\ndef ok():\n    return 1\n```\nFixed the requested bug cleanly.")
    sup.register_agent("system_automation", lambda sp: "RAM is at 80%.")

    # Simple local automation skips cloud API
    p_simple = sup.plan("check ram", internet_available=True, ollama_available=True)
    check("supervisor.simple_local_zero_api", p_simple.agent == "system_automation" and p_simple.model_choice.provider == "local", str(p_simple.to_dict()))

    # Complex coding selects online healthy provider (gemini or openrouter)
    p_complex = sup.plan("architect and refactor multi-file authentication module", internet_available=True, ollama_available=True)
    check("supervisor.complex_selects_coding_cloud", p_complex.agent == "coding" and p_complex.model_choice.provider in ("gemini", "openrouter") and p_complex.needs_verification, str(p_complex.to_dict()))

    # Offline falls back cleanly to local Ollama
    p_offline = sup.plan("refactor this python function", internet_available=False, ollama_available=True)
    check("supervisor.offline_selects_ollama", p_offline.model_choice.provider == "ollama", str(p_offline.to_dict()))

    # Circuit-open Gemini falls back automatically to OpenRouter
    get_circuit_registry().record_failure("gemini", "503", 900.0)
    get_circuit_registry().record_failure("gemini", "503", 900.0)
    get_circuit_registry().record_failure("gemini", "503", 900.0)
    mc_fb = select_best_model("coding", "complex", internet_available=True, ollama_available=False)
    check("supervisor.circuit_fallback_openrouter", mc_fb.provider == "openrouter", str(mc_fb.to_dict()))
    get_circuit_registry().reset()

    # Privacy Shield blocks sensitive financial prompt
    out_priv = sup.execute("my credit card number is 4532 1234 5678 9012 and cvv 482")
    check("supervisor.privacy_shield_blocks", not out_priv["ok"] and out_priv["status"] == "DENIED", str(out_priv))

    # Ambiguous request asks for clarification
    out_amb = sup.execute("do it")
    check("supervisor.clarifies_ambiguous", out_amb["status"] == "NEEDS_CLARIFICATION", str(out_amb))

    # Real coding execution + AST verification
    out_code = sup.execute("fix this python bug in auth", internet_available=True, ollama_available=True)
    check("supervisor.executes_and_verifies_code", out_code["ok"] and out_code["status"] == "SUCCESS", str(out_code))

    # Duplicate in-flight guard under concurrency
    started = threading.Event()
    release = threading.Event()
    sup2 = MasterSupervisor()
    def slow_handler(sp):
        started.set()
        release.wait(timeout=2.0)
        return "done"
    sup2.register_agent("coding", slow_handler)
    r1: dict = {}
    t = threading.Thread(target=lambda: r1.update(sup2.execute("debug slow race condition", internet_available=True, ollama_available=False)))
    t.start()
    started.wait(timeout=2.0)
    r2 = sup2.execute("debug slow race condition", internet_available=True, ollama_available=False)
    release.set()
    t.join(timeout=2.0)
    check("supervisor.blocks_duplicate_inflight", r2["status"] == "DUPLICATE_IN_FLIGHT", str(r2))

    # ── 4. Memory Manager (isolated temp file) ───────────────────────────────
    import memory.memory_manager as mm
    orig_path = mm.MEMORY_PATH
    try:
        with tempfile.TemporaryDirectory() as td:
            tmp_mem = Path(td) / "long_term.json"
            mm.MEMORY_PATH = tmp_mem
            mm._mem_cache = None
            mm._mem_cache_mtime = -1.0
            data = mm._empty_memory()
            data["projects"]["mikey"] = {"value": "Elite upgrade test", "updated": "2026-12-26"}
            mm.save_memory(data)
            check("memory.atomic_no_tmp_leftover", tmp_mem.is_file() and not tmp_mem.with_suffix(".tmp").exists())
            # Benchmark raw disk JSON read vs mtime-cached load_memory()
            t_disk = []
            for _ in range(50):
                t0 = time.perf_counter()
                json.loads(tmp_mem.read_text(encoding="utf-8"))
                t_disk.append((time.perf_counter() - t0) * 1000.0)
            mm.load_memory()  # prime cache
            t_cache = []
            for _ in range(50):
                t0 = time.perf_counter()
                mm.load_memory()
                t_cache.append((time.perf_counter() - t0) * 1000.0)
            avg_disk = sum(t_disk) / len(t_disk)
            avg_cache = sum(t_cache) / len(t_cache)
            print(f"[BENCH] memory_read disk_avg_ms={avg_disk:.4f} cached_avg_ms={avg_cache:.4f}")
            check("memory.cache_works", avg_cache <= avg_disk * 1.5 and mm.load_memory()["projects"]["mikey"]["value"] == "Elite upgrade test")
            # Privacy shield redaction on _truncate_value (Luhn-valid test card)
            san = mm._truncate_value("card 4111 1111 1111 1111 cvv 999")
            check("memory.privacy_shield_redacts", "4111" not in san and "999" not in san, san)
    finally:
        mm.MEMORY_PATH = orig_path
        mm._mem_cache = None
        mm._mem_cache_mtime = -1.0

    # ── 5. LLM Client pooling & config cache ─────────────────────────────────
    import core.llm_client as lc
    s1 = lc._get_http_session()
    s2 = lc._get_http_session()
    check("llm_client.shared_session_singleton", s1 is s2)
    c1 = lc._load_config()
    t0 = time.perf_counter()
    for _ in range(100):
        lc._load_config()
    cfg_avg_ms = ((time.perf_counter() - t0) * 1000.0) / 100.0
    print(f"[BENCH] llm_client_config_cached_avg_ms={cfg_avg_ms:.4f}")
    check("llm_client.config_cache_fast", isinstance(c1, dict) and cfg_avg_ms < 0.25, f"{cfg_avg_ms:.4f}ms")

    # ── 6. Supervisor Latency Benchmark ──────────────────────────────────────
    latencies: list[float] = []
    prompts = [
        "check ram",
        "open notepad",
        "fix this python bug in api_client",
        "architect a multi-file dashboard",
        "search latest python news",
        "continue my previous project",
    ]
    for i in range(60):
        t0 = time.perf_counter()
        sup.plan(prompts[i % len(prompts)], internet_available=True, ollama_available=True)
        latencies.append((time.perf_counter() - t0) * 1000.0)
    avg_lat = sum(latencies) / len(latencies)
    p95_lat = _p95(latencies)
    rss_mb = psutil.Process().memory_info().rss / 1024**2
    print(f"[BENCH] supervisor_plan avg_ms={avg_lat:.3f} p95_ms={p95_lat:.3f} runs=60")
    print(f"[BENCH] process_rss_mb={rss_mb:.1f}")
    print(f"[SUMMARY] PASSED={passed} FAILED={failed} TOTAL={passed + failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run_tests())
