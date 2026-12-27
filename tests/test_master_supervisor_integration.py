"""
tests/test_master_supervisor_integration.py — Stage 2 Live Integration Tests.

Deterministic mocked-provider suite covering all 20 Stage 2 requirements:
no paid API calls, no ElevenLabs calls, zero modifications to user config.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.accuracy_engine import validate_command, verify_code_blocks, verify_response
from core.master_supervisor import MasterSupervisor, select_best_model
from core.stability_engine import get_circuit_registry, get_task_guard
import core.llm_client as lc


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

    # Helper fake JarvisLive-like object that exercises the real methods from main.py
    def _make_fake_live():
        import main as m
        obj = object.__new__(m.JarvisLive)
        obj._loop = asyncio.new_event_loop()
        obj.session = MagicMock()
        obj._sent = []
        async def _fake_send(turns=None, turn_complete=True):
            obj._sent.append(turns)
        obj.session.send_client_content = _fake_send
        obj.ui = MagicMock()
        obj._logs = []
        obj.ui.write_log = obj._logs.append
        obj._owner_security = None
        obj._wake_enabled = False
        obj._awake = True
        obj._wake_phrase = "hey mikey"
        obj._master_supervisor = None
        return obj

    def _run_loop_briefly(loop):
        async def _drain():
            await asyncio.sleep(0.05)
        loop.run_until_complete(_drain())

    # 1. Live text-chat request uses MasterSupervisor
    get_circuit_registry().reset()
    live = _make_fake_live()
    try:
        live._on_text_command("architect and refactor multi-file authentication module")
        _run_loop_briefly(live._loop)
        check("1.text_chat_uses_supervisor", len(live._sent) == 1 and any("SUPERVISOR:" in x for x in live._logs), str(live._logs))

        # 2. Voice command uses supervised pipeline
        sp_v = live.supervise_voice_command("fix this python bug in auth")
        check("2.voice_uses_supervisor", sp_v is not None and sp_v.agent == "coding" and any("SUPERVISOR [voice]:" in x for x in live._logs), str(live._logs))
    finally:
        live._loop.close()

    # 3. Simple local command uses local route
    sup = MasterSupervisor()
    p_local = sup.plan("check ram", internet_available=True, ollama_available=True)
    check("3.simple_local_uses_local_route", p_local.model_choice.provider == "local" and p_local.agent == "system_automation", str(p_local.to_dict()))

    # 4. Complex coding task selects coding role
    p_code = sup.plan("refactor multi-file python backend API architecture", internet_available=True, ollama_available=False)
    check("4.complex_coding_selects_coding", p_code.agent == "coding" and p_code.needs_verification, str(p_code.to_dict()))

    # 5. Research task selects research role
    p_res = sup.plan("search latest python 3.13 release news", internet_available=True, ollama_available=False)
    check("5.research_selects_research", p_res.agent == "research", str(p_res.to_dict()))

    # 6. Provider failure triggers fallback via live _call_online_fallback()
    get_circuit_registry().reset()
    with patch("core.ai_dev_hub._get_provider_key", return_value="fake-key"), \
         patch("core.ai_dev_hub.call_openrouter_chat", return_value={"ok": False, "error": "503"}), \
         patch("core.gemini.text", return_value="Gemini fallback answer"):
        ok, txt, prov = lc._call_online_fallback([{"role": "user", "content": "hi"}], timeout=10)
        check("6.provider_failure_triggers_fallback", ok and prov == "gemini" and txt == "Gemini fallback answer", f"{ok},{prov},{txt}")

    # 7. Circuit-open provider is skipped automatically
    get_circuit_registry().reset()
    for _ in range(3):
        get_circuit_registry().record_failure("openrouter", "503", 500.0)
    or_called = {"n": 0}
    def _should_not_call(**kwargs):
        or_called["n"] += 1
        return {"ok": True, "text": "wrong"}
    with patch("core.ai_dev_hub._get_provider_key", return_value="fake-key"), \
         patch("core.ai_dev_hub.call_openrouter_chat", side_effect=_should_not_call), \
         patch("core.gemini.text", return_value="Healthy Gemini"):
        ok, txt, prov = lc._call_online_fallback([{"role": "user", "content": "hi"}], timeout=10)
        check("7.circuit_open_provider_skipped", ok and prov == "gemini" and or_called["n"] == 0, f"or_called={or_called['n']}, prov={prov}")
    get_circuit_registry().reset()

    # 8. Duplicate concurrent requests are blocked
    g = get_task_guard()
    key = "text:duplicate concurrent test"
    check("8.duplicate_concurrent_blocked", g.try_acquire(key) and not g.try_acquire(key))
    g.release(key)

    # 9. Privacy Shield blocks sensitive data in live text chat
    live2 = _make_fake_live()
    try:
        live2._on_text_command("my card is 4111 1111 1111 1111 and cvv 482")
        _run_loop_briefly(live2._loop)
        check("9.privacy_shield_blocks_text_chat", len(live2._sent) == 0 and any("PRIVACY:" in x for x in live2._logs), str(live2._logs))
    finally:
        live2._loop.close()

    # 10. Owner Security gate is preserved
    live3 = _make_fake_live()
    sec_mock = MagicMock()
    sec_mock.authorize_command.return_value = MagicMock(ok=False, message="Owner locked")
    live3._owner_security = sec_mock
    try:
        live3._on_text_command("open notepad")
        _run_loop_briefly(live3._loop)
        check("10.owner_security_preserved", len(live3._sent) == 0 and live3.ui.show_security_lock.called)
    finally:
        live3._loop.close()

    # 11. Unauthorized destructive actions are blocked
    d_res = validate_command("run_shell", "rm -rf C:/important", owner_approved=False)
    check("11.destructive_action_blocked", not d_res["allowed"] and d_res["decision"] == "APPROVAL_REQUIRED", str(d_res))

    # 12 & 13. Python AST validation (valid & invalid)
    iss_ok, chk_ok = verify_code_blocks("```python\ndef add(a, b):\n    return a + b\n```")
    iss_bad, _ = verify_code_blocks("```python\ndef broken(:\n    pass\n```")
    check("12.valid_python_ast_passes", len(iss_ok) == 0 and "python_ast_block_1" in chk_ok)
    check("13.invalid_python_ast_fails", len(iss_bad) == 1)

    # 14 & 15. JSON validation (valid & invalid)
    j_ok, j_chk = verify_code_blocks('```json\n{"status": "ok"}\n```')
    j_bad, _ = verify_code_blocks('```json\n{"status": }\n```')
    check("14.valid_json_passes", len(j_ok) == 0 and "json_block_1" in j_chk)
    check("15.invalid_json_fails", len(j_bad) == 1)

    # 16. Offline mode uses local provider
    p_off = sup.plan("refactor this python function", internet_available=False, ollama_available=True)
    check("16.offline_uses_ollama", p_off.model_choice.provider == "ollama")

    # 17. ElevenLabs excluded from LLM provider selection & circuit breaker
    reg = get_circuit_registry()
    reg.record_failure("elevenlabs", "ignored", 10.0)
    mc = select_best_model("coding", "complex", internet_available=True, ollama_available=True)
    check("17.elevenlabs_excluded_from_llm", mc.provider != "elevenlabs" and "elevenlabs" not in reg.snapshot())

    # 18. GUI / non-blocking text command dispatch latency (< 50 ms)
    live4 = _make_fake_live()
    try:
        t0 = time.perf_counter()
        live4._on_text_command("open calculator")
        dt_ms = (time.perf_counter() - t0) * 1000.0
        _run_loop_briefly(live4._loop)
        print(f"[BENCH] text_command_dispatch_ms={dt_ms:.3f}")
        check("18.gui_non_blocking_fast_dispatch", dt_ms < 50.0, f"{dt_ms:.2f}ms")
    finally:
        live4._loop.close()

    # 19. Existing conversation context preserved in _call_online_fallback()
    captured: dict = {}
    def _capture_or(messages, **kwargs):
        captured["messages"] = messages
        return {"ok": True, "text": "ok"}
    hist = [
        {"role": "system", "content": "You are MIKEY."},
        {"role": "user", "content": "My project is MIKEY."},
        {"role": "assistant", "content": "Got it."},
        {"role": "user", "content": "What is my project?"},
    ]
    with patch("core.ai_dev_hub._get_provider_key", return_value="fake-key"), \
         patch("core.ai_dev_hub.call_openrouter_chat", side_effect=_capture_or):
        ok, _, _ = lc._call_online_fallback(hist, timeout=10)
        check("19.conversation_context_preserved", ok and len(captured.get("messages", [])) == 4)

    # 20. Verification failure triggers bounded fallback to next healthy provider
    get_circuit_registry().reset()
    with patch("core.ai_dev_hub._get_provider_key", return_value="fake-key"), \
         patch("core.ai_dev_hub.call_openrouter_chat", return_value={"ok": True, "text": "```python\ndef bad(:\n```"}), \
         patch("core.gemini.text", return_value="```python\ndef good():\n    return 1\n```"):
        ok, txt, prov = lc._call_online_fallback([{"role": "user", "content": "fix this python bug"}], timeout=10)
        check("20.verification_failure_triggers_bounded_fallback", ok and prov == "gemini" and "def good" in txt, f"{ok},{prov},{txt}")

    print(f"[SUMMARY] PASSED={passed} FAILED={failed} TOTAL={passed + failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run_tests())
