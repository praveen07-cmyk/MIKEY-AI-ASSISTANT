"""
actions/api_health_monitor.py — Tool interface for API Health & Expiry Monitor.
"""
from __future__ import annotations

from core import outcome
from core.api_health_monitor import APIHealthMonitor, is_excluded


def _get_monitor(player) -> APIHealthMonitor:
    if player is not None:
        win = getattr(player, "_win", None)
        existing = getattr(win, "api_health_monitor", None)
        if existing is not None:
            return existing
        eng = getattr(player, "_api_health_monitor", None)
        if eng is not None:
            return eng
    return APIHealthMonitor()


def api_health_action(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = parameters or {}
        action = str(p.get("action") or "status").strip().lower()
        mon = _get_monitor(player)

        if action == "status":
            return outcome.done("api_health_monitor", providers=mon.get_results())
        if action == "check_all":
            return outcome.done("api_health_monitor", providers=mon.check_all(force=True))
        if action == "check_provider":
            pid = str(p.get("provider") or "").strip()
            if not pid or is_excluded(pid):
                return outcome.failed("api_health_monitor", "Provider is missing or excluded from monitoring.")
            res = mon.check_provider(pid, force=True)
            if res is None:
                return outcome.failed("api_health_monitor", f"Provider '{pid}' not found or excluded.")
            return outcome.done("api_health_monitor", provider=res.to_dict())
        if action == "history":
            return outcome.done("api_health_monitor", history=mon.get_history(limit=25))
        return outcome.failed("api_health_monitor", f"Unknown action: {action}")
    except Exception as e:
        return outcome.failed("api_health_monitor", f"API Health Monitor error: {e}")


TOOL = {
    "name": "api_health_monitor",
    "description": (
        "Checks API health, expiry status, and failure history for MIKEY's "
        "monitored providers (OpenRouter, Gemini, GitHub, Whisper, and other "
        "configured integrations). Excludes excluded providers automatically."
    ),
    "brief": "API health, expiry, and failure monitor.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "status | check_all | check_provider | history"},
            "provider": {"type": "STRING", "description": "Provider id, e.g. openrouter | gemini | github | whisper"},
        },
        "required": ["action"],
    },
    "handler": api_health_action,
}
