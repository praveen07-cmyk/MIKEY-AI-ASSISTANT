"""
actions/command_router.py — Auto-discovered tool interface for Stage 4 Command Router.
"""
from __future__ import annotations

from core import outcome
from core.command_router import INTENT_CATEGORIES, route_command


def command_router_action(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = parameters or {}
        action = str(p.get("action") or "route").strip().lower()
        if action == "categories":
            return outcome.done("command_router", categories=list(INTENT_CATEGORIES))
        if action == "route":
            dec = route_command(str(p.get("command") or ""), log_ledger=bool(p.get("log_ledger", False)))
            if dec.blocked:
                return outcome.failed("command_router", dec.reason)
            return outcome.done("command_router", **dec.to_dict())
        return outcome.failed("command_router", f"Unknown action: {action}")
    except Exception as e:
        return outcome.failed("command_router", f"Command router error: {e}")


TOOL = {
    "name": "command_router",
    "description": (
        "Deterministically classifies English, Tamil, and Tanglish commands into "
        "10 intent categories and routes them to the right MIKEY tool without "
        "unnecessary AI API calls."
    ),
    "brief": "Deterministic multilingual intent classifier & tool router.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "route | categories"},
            "command": {"type": "STRING", "description": "User command text"},
            "log_ledger": {"type": "BOOLEAN"},
        },
        "required": ["action"],
    },
    "handler": command_router_action,
}
