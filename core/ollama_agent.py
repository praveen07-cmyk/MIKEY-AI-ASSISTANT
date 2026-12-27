"""
core/ollama_agent.py — Offline AI Developer, Model Capabilities & Local Agent.

Uses ONLY local Ollama (`http://localhost:11434`, e.g. `qwen2.5:3b`), locally
cached Whisper STT, Windows SAPI offline TTS, and MIKEY's existing local tools.

STRICT OFFLINE & HONESTY GUARANTEES:
- NEVER calls OpenRouter, Gemini, ElevenLabs, or any cloud API.
- NEVER downloads or deletes Ollama models automatically.
- Reports model capabilities honestly for an 8 GB RAM laptop.
- NEVER claims tests passed without actually running them.
- Persists 6-stage agent workflow state (Plan -> Analyze -> Code -> Test ->
  Review -> Report) for inspection and recovery after interruption.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from core.offline_mode import (
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_URL,
    check_ollama_server,
    find_ollama_executable,
    list_local_ollama_models,
)
from core.offline_tools import is_action_destructive
from core.project_intel import ProjectIndex

try:
    import httpx
    HAVE_HTTPX = True
except Exception:  # pragma: no cover
    httpx = None  # type: ignore[assignment]
    HAVE_HTTPX = False

_ROOT = Path(__file__).resolve().parent.parent
_STATE_REL = Path(".mikey_dev") / "ollama_agent_state.json"
_MEM_REL = Path(".mikey_dev") / "project_memory.json"

DEFAULT_NUM_CTX = 2048      # Tuned for 8 GB RAM laptops
DEFAULT_KEEP_ALIVE = "5m"   # Avoids repeated cold model reloads
STAGES = ("Plan", "Analyze", "Code", "Test", "Review", "Report")
SUPPORTED_CODE_LANGUAGES = ("Python", "Java", "JavaScript", "React", "HTML", "CSS")

_LAST_INFERENCE_METRICS: dict = {"model": "", "tokens": 0, "elapsed_ms": 0, "tok_per_sec": 0.0}


# ── Model Capability Indicators (Honest, 8 GB RAM-Aware) ─────────────────────

def get_model_capabilities(model_name: str) -> dict:
    """Return honest capability ratings for a locally installed Ollama model."""
    m = (model_name or "").strip().lower()
    if "qwen2.5" in m and "3b" in m:
        return {
            "model": model_name,
            "coding": "Good (Python/JS/React/HTML/CSS/Java snippets, small refactors)",
            "reasoning": "Moderate (structured multi-step plans; verify complex math/logic)",
            "tool_calling": "Limited (JSON/text instructions reliable; native tool_calls may return None)",
            "ram_profile": "~2.0-2.8 GB RAM (well suited for 8 GB laptop)",
            "languages": list(SUPPORTED_CODE_LANGUAGES),
        }
    if "coder" in m:
        return {
            "model": model_name,
            "coding": "Strong (code-tuned local model)",
            "reasoning": "Moderate",
            "tool_calling": "Limited-Moderate",
            "ram_profile": "Depends on parameter size (watch RAM on 8 GB laptop)",
            "languages": list(SUPPORTED_CODE_LANGUAGES),
        }
    return {
        "model": model_name,
        "coding": "Basic-Moderate (unprofiled local model)",
        "reasoning": "Basic-Moderate (verify critical outputs)",
        "tool_calling": "Unverified",
        "ram_profile": "Unknown — monitor RAM usage on 8 GB laptop",
        "languages": list(SUPPORTED_CODE_LANGUAGES),
    }


def detect_installed_models_with_caps(url: str = DEFAULT_OLLAMA_URL) -> dict:
    """Detect locally installed Ollama models with honest capability ratings."""
    exe = find_ollama_executable()
    running, model_ok, detail = check_ollama_server(url=url, timeout=2.0)
    models = list_local_ollama_models(url=url, timeout=2.0) if running else []
    return {
        "ollama_exe": exe,
        "running": running,
        "model_ready": model_ok,
        "detail": detail,
        "models": [get_model_capabilities(m) for m in models],
    }


# ── Offline Voice Status & Windows SAPI TTS ──────────────────────────────────

def offline_voice_status() -> dict:
    """Report real offline STT (Whisper) and offline TTS (Windows SAPI) availability."""
    whisper_ready = False
    try:
        from core.api_health_monitor import _whisper_cache_present
        whisper_ready, _ = _whisper_cache_present()
    except Exception:
        pass

    sapi_voices: list[str] = []
    if sys.platform == "win32":
        try:
            import win32com.client
            speaker = win32com.client.Dispatch("SAPI.SpVoice")
            voices = speaker.GetVoices()
            sapi_voices = [str(voices.Item(i).GetDescription()).split(" - ")[0] for i in range(voices.Count)]
        except Exception:
            pass

    return {
        "offline_stt": "faster-whisper-base (cached locally)" if whisper_ready else "unavailable",
        "offline_stt_ready": whisper_ready,
        "offline_tts": f"Windows SAPI ({len(sapi_voices)} voice(s))" if sapi_voices else "unavailable",
        "offline_tts_ready": len(sapi_voices) > 0,
        "offline_tts_voices": sapi_voices,
        "languages_note": (
            "English offline via Windows SAPI + Whisper STT. "
            "Tamil/Tanglish STT supported locally via Whisper; native Tamil TTS "
            "requires a Tamil Windows voice pack or online ElevenLabs Jessica (Internet Required)."
        ),
        "elevenlabs_tts": "Optional online provider (Internet Required when offline)",
    }


def speak_offline(text: str, voice_name: str = "Microsoft Zira Desktop") -> dict:
    """Speak text locally using Windows SAPI COM with zero cloud API calls."""
    msg = (text or "").strip()
    if not msg:
        return {"ok": False, "error": "Empty text."}
    try:
        from core.privacy_shield import scan_text
        ps_check = scan_text(msg, source="offline_tts")
        if ps_check.blocked:
            return {"ok": False, "error": ps_check.alert}
    except Exception:
        pass
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows SAPI TTS is only supported on Windows."}
    try:
        import win32com.client
        speaker = win32com.client.Dispatch("SAPI.SpVoice")
        voices = speaker.GetVoices()
        for i in range(voices.Count):
            desc = str(voices.Item(i).GetDescription())
            if voice_name.lower() in desc.lower():
                speaker.Voice = voices.Item(i)
                break
        speaker.Speak(msg[:500])
        return {"ok": True, "engine": "windows_sapi_com", "voice": voice_name}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── Local-Only Ollama Chat Helper (Zero Cloud Fallback) ──────────────────────

def _ollama_chat(
    messages: list[dict],
    model: str = DEFAULT_OLLAMA_MODEL,
    url: str = DEFAULT_OLLAMA_URL,
    num_predict: int = 450,
    timeout: float = 90.0,
    num_ctx: int = DEFAULT_NUM_CTX,
    temperature: float = 0.2,
) -> tuple[bool, str, str]:
    """Send a chat request strictly to local Ollama — NEVER calls cloud APIs."""
    if not HAVE_HTTPX:
        return False, "", "httpx not installed."
    models = list_local_ollama_models(url=url, timeout=2.0)
    if not models:
        return False, "", "Offline — Local AI Unavailable (Ollama not running or no local model)."
    chosen = select_local_model(preferred=model, installed=models)
    t0 = time.monotonic()
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(
                url.rstrip("/") + "/api/chat",
                json={
                    "model": chosen,
                    "messages": messages,
                    "stream": False,
                    "keep_alive": DEFAULT_KEEP_ALIVE,
                    "options": {
                        "num_predict": num_predict,
                        "num_ctx": num_ctx,
                        "temperature": temperature,
                    },
                },
            )
        if r.status_code != 200:
            return False, "", f"Ollama HTTP {r.status_code}"
        data = r.json()
        ev_n = int(data.get("eval_count") or 0)
        ev_ns = int(data.get("eval_duration") or 0)
        ms = int((time.monotonic() - t0) * 1000)
        tps = round(ev_n / (ev_ns / 1e9), 1) if (ev_n and ev_ns) else 0.0
        _LAST_INFERENCE_METRICS.update({
            "model": chosen, "tokens": ev_n, "elapsed_ms": ms, "tok_per_sec": tps,
        })
        txt = str((data.get("message") or {}).get("content") or "").strip()
        return (True, txt, chosen) if txt else (False, "", "Empty Ollama response.")
    except Exception as e:
        return False, "", f"Ollama error: {type(e).__name__}: {e}"


def select_local_model(preferred: str = "", installed: Optional[list[str]] = None) -> str:
    """Configurable local model selector with safe fallback across installed models."""
    avail = installed if installed is not None else list_local_ollama_models(timeout=2.0)
    if not avail:
        return preferred or DEFAULT_OLLAMA_MODEL
    if preferred and preferred in avail:
        return preferred
    if DEFAULT_OLLAMA_MODEL in avail:
        return DEFAULT_OLLAMA_MODEL
    return avail[0]


# ── Project-Specific Memory (Privacy Shield Protected, User-Controlled) ──────

def _mem_path(workspace: Path) -> Path:
    return workspace / _MEM_REL


def save_project_memory(key: str, value: str, workspace: Optional[str | Path] = None) -> dict:
    ws = Path(workspace).resolve() if workspace else _ROOT
    k = (key or "").strip()[:80]
    v = (value or "").strip()[:2000]
    if not k or not v:
        return {"ok": False, "error": "Key and value are required."}
    try:
        from core.privacy_shield import scan_text
        ps = scan_text(f"{k}: {v}", source="project_memory")
        if ps.blocked:
            return {"ok": False, "error": ps.alert}
    except Exception:
        pass
    p = _mem_path(ws)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[k] = {"value": v, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return {"ok": True, "key": k, "count": len(data)}


def load_project_memory(query: str = "", workspace: Optional[str | Path] = None) -> dict:
    ws = Path(workspace).resolve() if workspace else _ROOT
    p = _mem_path(ws)
    if not p.is_file():
        return {"ok": True, "count": 0, "items": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": True, "count": 0, "items": {}}
    q = (query or "").strip().lower()
    if q:
        data = {
            k: v for k, v in data.items()
            if q in k.lower() or q in str((v or {}).get("value", "")).lower()
        }
    return {"ok": True, "count": len(data), "items": data}


def clear_project_memory(key: str = "", workspace: Optional[str | Path] = None) -> dict:
    ws = Path(workspace).resolve() if workspace else _ROOT
    p = _mem_path(ws)
    if not p.is_file():
        return {"ok": True, "cleared": True}
    if not key:
        p.unlink(missing_ok=True)
        return {"ok": True, "cleared": "all"}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        data.pop(key, None)
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return {"ok": True, "deleted": key}
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── Dual-Mode Agentic Tool Loop (JSON + Native Fallback) ─────────────────────

def _extract_json_action(text: str) -> Optional[dict]:
    """Extract a JSON tool call or final answer from a model reply."""
    s = (text or "").strip()
    if s.startswith("```"):
        lines = [l for l in s.splitlines() if not l.strip().startswith("```")]
        s = "\n".join(lines).strip()
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        obj = json.loads(s[start:end + 1])
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def run_agentic_loop(
    user_goal: str,
    tool_registry: dict[str, callable],
    *,
    model: str = "",
    max_iterations: int = 4,
    timeout_per_step: float = 45.0,
) -> dict:
    """
    Execute Understand -> Plan -> Select Tool -> Execute -> Observe -> Verify -> Respond
    strictly against local Ollama using reliable JSON tool calling (proven reliable
    on qwen2.5:3b where native Ollama tool_calls returns None).
    """
    goal = (user_goal or "").strip()
    if not goal:
        return {"ok": False, "error": "Goal cannot be empty."}
    if is_action_destructive(goal):
        return {"ok": False, "confirm_required": True, "error": "Risky/destructive action requires owner approval."}

    import inspect
    tool_names = sorted(tool_registry.keys())
    tool_sigs = []
    for n in tool_names:
        try:
            tool_sigs.append(f"{n}{inspect.signature(tool_registry[n])}")
        except Exception:
            tool_sigs.append(n)
    sys_prompt = (
        "You are MIKEY's offline agent. Available tools (use EXACT parameter names):\n"
        + "\n".join(f"- {s}" for s in tool_sigs) + "\n"
        "Respond ONLY with ONE JSON object:\n"
        '- To call a tool: {"tool": "<name>", "args": {<exact_param>:<value>}}\n'
        '- To finish: {"final": "<concise verified answer>"}\n'
        "Never fabricate tool results or answer before executing the tool."
    )
    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": goal},
    ]
    trace: list[dict] = []
    used_model = model

    for step_idx in range(1, max(1, min(8, max_iterations)) + 1):
        ok, reply, info = _ollama_chat(
            messages, model=model, num_predict=180,
            timeout=timeout_per_step, temperature=0.1,
        )
        if not ok:
            return {"ok": False, "step": step_idx, "error": info, "trace": trace}
        used_model = info
        obj = _extract_json_action(reply)
        if obj is None:
            trace.append({"step": step_idx, "type": "response", "text": reply[:500]})
            return {"ok": True, "model": used_model, "answer": reply, "trace": trace, "metrics": dict(_LAST_INFERENCE_METRICS)}

        if "final" in obj:
            ans = str(obj["final"])
            trace.append({"step": step_idx, "type": "final", "text": ans[:500]})
            return {"ok": True, "model": used_model, "answer": ans, "trace": trace, "metrics": dict(_LAST_INFERENCE_METRICS)}

        t_name = str(obj.get("tool") or "").strip()
        t_args = obj.get("args") if isinstance(obj.get("args"), dict) else {}
        if t_name not in tool_registry:
            obs = f"ERROR: Unknown tool '{t_name}'. Allowed: {tool_names}"
            trace.append({"step": step_idx, "type": "invalid_tool", "tool": t_name, "observation": obs})
            messages.append({"role": "assistant", "content": reply})
            messages.append({"role": "user", "content": f"Observation: {obs}"})
            continue

        if is_action_destructive(json.dumps(t_args)):
            return {
                "ok": False, "confirm_required": True,
                "error": f"Tool '{t_name}' requested a risky action requiring approval.",
                "trace": trace,
            }
        try:
            res = tool_registry[t_name](**t_args)
            obs = json.dumps(res)[:1000] if not isinstance(res, str) else res[:1000]
            trace.append({"step": step_idx, "type": "tool_exec", "tool": t_name, "args": t_args, "observation": obs})
        except Exception as e:
            obs = f"TOOL_ERROR: {type(e).__name__}: {e}"
            trace.append({"step": step_idx, "type": "tool_error", "tool": t_name, "observation": obs})
        messages.append({"role": "assistant", "content": reply})
        messages.append({"role": "user", "content": f"Observation: {obs}\nNow respond with {{\"final\": \"...\"}} or another tool call."})

    return {"ok": False, "error": "Max agent iterations reached.", "trace": trace, "model": used_model}


def get_offline_status_snapshot() -> dict:
    """Compact snapshot for MIKEY UI: status, model, RAM, tok/s, voice."""
    import psutil
    vm = psutil.virtual_memory()
    ol_mb = sum(
        p.memory_info().rss for p in psutil.process_iter(["name"])
        if "ollama" in (p.info["name"] or "").lower()
    ) / (1024 ** 2)
    models = detect_installed_models_with_caps()
    voice = offline_voice_status()
    return {
        "ollama_running": models["running"],
        "models": [m["model"] for m in models["models"]],
        "model_caps": models["models"],
        "ram_used_gb": round(vm.used / (1024 ** 3), 2),
        "ram_total_gb": round(vm.total / (1024 ** 3), 2),
        "ram_percent": round(vm.percent, 1),
        "ollama_ram_mb": round(ol_mb, 1),
        "last_metrics": dict(_LAST_INFERENCE_METRICS),
        "voice": voice,
    }


# ── 6-Stage Local Agent Workflow (Plan -> Analyze -> Code -> Test -> Review -> Report) ──

def _state_path(workspace: Path) -> Path:
    return workspace / _STATE_REL


def _save_state(workspace: Path, state: dict) -> None:
    p = _state_path(workspace)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=2), encoding="utf-8")


def load_agent_state(workspace: Optional[str | Path] = None) -> dict:
    ws = Path(workspace).resolve() if workspace else _ROOT
    p = _state_path(ws)
    if not p.is_file():
        return {"ok": False, "error": "No saved local agent workflow state."}
    try:
        return {"ok": True, **json.loads(p.read_text(encoding="utf-8"))}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def run_local_agent_workflow(
    goal: str,
    workspace: Optional[str | Path] = None,
    model: str = DEFAULT_OLLAMA_MODEL,
    execute_tests: bool = False,
    pytest_target: str = "",
) -> dict:
    """
    Execute MIKEY's strictly offline 6-stage developer workflow:
      Plan -> Analyze -> Code -> Test -> Review -> Report

    - Never calls any cloud API.
    - Persists state after every stage so interrupted runs can be inspected/resumed.
    - Blocks destructive goals until explicitly confirmed by the owner.
    - Never claims tests passed without actually running pytest.
    """
    goal_clean = (goal or "").strip()
    if not goal_clean:
        return {"ok": False, "error": "Goal cannot be empty."}
    if is_action_destructive(goal_clean):
        return {
            "ok": False,
            "confirm_required": True,
            "error": "Destructive goal detected — explicit owner confirmation required before execution.",
        }
    try:
        from core.privacy_shield import scan_text
        ps = scan_text(goal_clean, source="ollama_agent")
        if ps.blocked:
            return {"ok": False, "error": ps.alert}
    except Exception:
        pass

    ws = Path(workspace).resolve() if workspace else _ROOT
    state: dict = {
        "id": f"local_job_{int(time.time())}",
        "goal": goal_clean,
        "workspace": str(ws),
        "model": model,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "current_stage": "Plan",
        "completed_stages": [],
        "outputs": {},
        "status": "running",
    }
    _save_state(ws, state)

    # 1. Plan (local Ollama structured reasoning)
    ok_p, plan_txt, used_model = _ollama_chat(
        [
            {"role": "system", "content": "You are MIKEY running strictly offline. Produce a concise numbered engineering plan (max 5 steps). Do not claim certainty beyond available context."},
            {"role": "user", "content": f"Goal: {goal_clean}"},
        ],
        model=model, num_predict=260,
    )
    if not ok_p:
        state["status"] = "failed"
        state["error"] = used_model
        _save_state(ws, state)
        return {"ok": False, "stage": "Plan", "error": used_model, "state_file": str(_state_path(ws))}
    state["model"] = used_model
    state["outputs"]["Plan"] = plan_txt
    state["completed_stages"].append("Plan")

    # 2. Analyze (real local ProjectIndex scan)
    state["current_stage"] = "Analyze"
    idx = ProjectIndex(ws)
    scan = idx.scan()
    state["outputs"]["Analyze"] = {
        "file_count": scan.get("file_count", 0),
        "total_lines": scan.get("total_lines", 0),
        "syntax_errors": scan.get("syntax_errors", 0),
        "health_score": (scan.get("health") or {}).get("score", 0),
    }
    state["completed_stages"].append("Analyze")
    _save_state(ws, state)

    # 3. Code (proposal / test generation via local Ollama — never silently overwrites files)
    state["current_stage"] = "Code"
    ok_c, code_txt, err_c = _ollama_chat(
        [
            {"role": "system", "content": "Provide minimal, clean code or unit test guidance for Python/Java/JS/React/HTML/CSS. Clearly note assumptions."},
            {"role": "user", "content": f"Goal: {goal_clean}\nPlan:\n{plan_txt[:700]}"},
        ],
        model=used_model, num_predict=360,
    )
    state["outputs"]["Code"] = code_txt if ok_c else f"Skipped/Error: {err_c}"
    state["completed_stages"].append("Code")
    _save_state(ws, state)

    # 4. Test (honest: only runs tests when explicitly requested; falls back to stdlib unittest if pytest absent)
    state["current_stage"] = "Test"
    if execute_tests:
        import importlib.util
        has_pytest = importlib.util.find_spec("pytest") is not None
        if has_pytest:
            cmd = [sys.executable, "-m", "pytest", "-q"]
            if pytest_target:
                cmd.append(pytest_target)
            runner = "pytest"
        else:
            cmd = [sys.executable, "-m", "unittest", "discover", "-s", str(ws), "-p", "test_*.py"]
            runner = "unittest"
        try:
            proc = subprocess.run(
                cmd, cwd=str(ws), capture_output=True, text=True, timeout=60.0,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            state["outputs"]["Test"] = {
                "executed": True,
                "runner": runner,
                "passed": proc.returncode == 0,
                "returncode": proc.returncode,
                "summary": ((proc.stdout or "") + (proc.stderr or "")).strip()[:800],
            }
        except Exception as e:
            state["outputs"]["Test"] = {"executed": True, "runner": runner, "passed": False, "error": str(e)}
    else:
        state["outputs"]["Test"] = {"executed": False, "note": "Tests not executed in this run."}
    state["completed_stages"].append("Test")
    _save_state(ws, state)

    # 5. Review (local summary check)
    state["current_stage"] = "Review"
    test_info = state["outputs"]["Test"]
    state["outputs"]["Review"] = (
        f"Plan generated ({len(plan_txt)} chars), workspace indexed "
        f"({state['outputs']['Analyze']['file_count']} files, health "
        f"{state['outputs']['Analyze']['health_score']}/100), "
        f"code proposal generated ({len(str(state['outputs']['Code']))} chars), "
        f"tests executed={test_info.get('executed')}."
    )
    state["completed_stages"].append("Review")

    # 6. Report
    state["current_stage"] = "Report"
    state["status"] = "completed"
    state["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    state["completed_stages"].append("Report")
    _save_state(ws, state)
    return {"ok": True, "state_file": str(_state_path(ws)), **state}
