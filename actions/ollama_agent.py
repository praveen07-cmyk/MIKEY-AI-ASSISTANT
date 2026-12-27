"""
actions/ollama_agent.py — Tool interface for MIKEY's Offline Ollama Developer & Voice Agent.
"""
from __future__ import annotations

from core import outcome
from core.ollama_agent import (
    detect_installed_models_with_caps,
    load_agent_state,
    offline_voice_status,
    run_local_agent_workflow,
    speak_offline,
)


def ollama_agent_action(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = parameters or {}
        action = str(p.get("action") or "models").strip().lower()
        if action == "models":
            return outcome.done("ollama_agent", **detect_installed_models_with_caps())
        if action == "voice_status":
            return outcome.done("ollama_agent", **offline_voice_status())
        if action == "speak_offline":
            res = speak_offline(str(p.get("text") or ""))
            return outcome.done("ollama_agent", **res) if res.get("ok") else outcome.failed("ollama_agent", res.get("error", "failed"))
        if action == "run_workflow":
            res = run_local_agent_workflow(
                str(p.get("goal") or ""),
                execute_tests=bool(p.get("execute_tests", False)),
                pytest_target=str(p.get("pytest_target") or ""),
            )
            return outcome.done("ollama_agent", **res) if res.get("ok") else outcome.failed("ollama_agent", res.get("error", "failed"))
        if action == "resume":
            res = load_agent_state()
            return outcome.done("ollama_agent", **res) if res.get("ok") else outcome.failed("ollama_agent", res.get("error", "no state"))
        return outcome.failed("ollama_agent", f"Unknown action: {action}")
    except Exception as e:
        return outcome.failed("ollama_agent", f"Ollama agent error: {e}")


TOOL = {
    "name": "ollama_agent",
    "description": (
        "Strictly offline AI developer & voice assistant powered by local Ollama "
        "(qwen2.5:3b), local Whisper STT, and Windows SAPI TTS. Zero cloud fallback."
    ),
    "brief": "Offline Ollama developer agent, capabilities, and local TTS.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "models | voice_status | speak_offline | run_workflow | resume"},
            "goal": {"type": "STRING"},
            "text": {"type": "STRING"},
            "execute_tests": {"type": "BOOLEAN"},
            "pytest_target": {"type": "STRING"},
        },
        "required": ["action"],
    },
    "handler": ollama_agent_action,
}
