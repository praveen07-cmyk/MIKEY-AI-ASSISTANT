"""
actions/super_vision.py — Tool interface for Super Vision, Smart App Launch & Action Ledger.
"""
from __future__ import annotations

from core import outcome
from core.super_vision import (
    clear_emergency_stop,
    discover_installed_apps,
    get_action_ledger,
    get_super_vision_snapshot,
    smart_open_app,
    trigger_emergency_stop,
)


def super_vision_action(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = parameters or {}
        action = str(p.get("action") or "snapshot").strip().lower()
        win = getattr(player, "_win", None) if player is not None else None
        sec = getattr(win, "owner_security", None) if win is not None else None

        if action == "snapshot":
            return outcome.done("super_vision", **get_super_vision_snapshot(owner_security=sec))
        if action == "apps":
            return outcome.done("super_vision", apps=discover_installed_apps(force_refresh=bool(p.get("refresh", False))))
        if action == "open_app":
            res = smart_open_app(
                str(p.get("app") or ""),
                open_fallback_url=bool(p.get("open_fallback_url", False)),
                owner_security=sec,
            )
            return outcome.done("super_vision", **res) if res.get("ok") else outcome.failed("super_vision", f"{res.get('status')}: {res.get('error') or res.get('official_url') or 'not verified'}")
        if action == "ledger":
            return outcome.done("super_vision", entries=get_action_ledger(int(p.get("limit", 40))))
        if action == "emergency_stop":
            return outcome.done("super_vision", **trigger_emergency_stop(str(p.get("reason") or "Owner requested stop")))
        if action == "resume":
            return outcome.done("super_vision", **clear_emergency_stop())
        return outcome.failed("super_vision", f"Unknown action: {action}")
    except Exception as e:
        return outcome.failed("super_vision", f"Super Vision error: {e}")


TOOL = {
    "name": "super_vision",
    "description": (
        "Live Windows telemetry snapshot, deterministic installed-app discovery and "
        "verified launching (with official-site fallback when missing), verified action "
        "audit ledger, and safe Emergency Stop."
    ),
    "brief": "Super Vision dashboard, smart app launcher, action ledger, emergency stop.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "snapshot | apps | open_app | ledger | emergency_stop | resume"},
            "app": {"type": "STRING"},
            "open_fallback_url": {"type": "BOOLEAN"},
            "refresh": {"type": "BOOLEAN"},
            "reason": {"type": "STRING"},
            "limit": {"type": "INTEGER"},
        },
        "required": ["action"],
    },
    "handler": super_vision_action,
}
