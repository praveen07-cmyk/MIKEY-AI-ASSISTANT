"""
actions/self_healing.py — Tool interface for MIKEY Self-Healing & Maintenance Engine.
"""
from __future__ import annotations

from core import outcome
from core.self_healing import (
    check_update_candidates, diagnose_issue, get_healing_history,
    rollback_repair, self_scan,
)


def self_healing_action(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = parameters or {}
        action = str(p.get("action") or "scan").strip().lower()
        if action == "scan":
            return outcome.done("self_healing", **self_scan())
        if action == "diagnose":
            return outcome.done("self_healing", **diagnose_issue(str(p.get("component") or "unknown"), str(p.get("error") or "")))
        if action == "history":
            return outcome.done("self_healing", **get_healing_history())
        if action == "rollback":
            res = rollback_repair(str(p.get("checkpoint_id") or ""))
            return outcome.done("self_healing", **res) if res.get("ok") else outcome.failed("self_healing", res.get("error", "failed"))
        if action == "check_updates":
            return outcome.done("self_healing", **check_update_candidates())
        return outcome.failed("self_healing", f"Unknown action: {action}")
    except Exception as e:
        return outcome.failed("self_healing", f"Self-healing error: {e}")


TOOL = {
    "name": "self_healing",
    "description": (
        "Scans MIKEY subsystems, diagnoses failures, tracks repair history, "
        "rolls back verified checkpoints, and audits installed package versions."
    ),
    "brief": "Self-healing scan, diagnosis, rollback, and update audit.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "scan | diagnose | history | rollback | check_updates"},
            "component": {"type": "STRING"},
            "error": {"type": "STRING"},
            "checkpoint_id": {"type": "STRING"},
        },
        "required": ["action"],
    },
    "handler": self_healing_action,
}
