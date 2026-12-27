"""
actions/usb_repair.py — Voice/tool interface for MIKEY's USB Master Repair Engine.

Strictly read-only by default. Repair/format operations are never executed
silently by voice — they require explicit owner confirmation in the UI.
"""
from __future__ import annotations

from core import outcome
from core.usb_repair import (
    USBRepairEngine,
    detect_recovery_tools,
    list_usb_devices,
)


def _get_engine(player) -> USBRepairEngine:
    sec = None
    if player is not None:
        win = getattr(player, "_win", None)
        sec = getattr(win, "owner_security", None)
        existing = getattr(win, "usb_repair_engine", None)
        if existing is not None:
            return existing
    return USBRepairEngine(owner_security=sec)


def usb_repair_action(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = parameters or {}
        action = str(p.get("action") or "list").strip().lower()
        eng = _get_engine(player)

        if action == "list":
            devs = [d.to_dict() for d in list_usb_devices(include_all=False)]
            return outcome.done("usb_repair", action="list", count=len(devs), devices=devs)

        if action == "check_tools":
            return outcome.done("usb_repair", action="check_tools", tools=detect_recovery_tools())

        if action == "history":
            return outcome.done("usb_repair", action="history", entries=eng.history.load()[-10:])

        if action == "diagnose":
            dl = str(p.get("drive") or "").strip()
            res = eng.scan_readonly(dl)
            if not res.get("ok"):
                return outcome.failed("usb_repair", res.get("error", "scan failed"))
            if player is not None:
                try:
                    player.show_content(
                        f"USB SCAN · {res['drive']}",
                        f"Status: {res['status']}\n{res['summary_en']}\n{res['summary_ta']}",
                    )
                except Exception:
                    pass
            return outcome.done("usb_repair", action="diagnose", **{k: v for k, v in res.items() if k != "output_sample"})

        if action == "plan":
            dl = str(p.get("drive") or "").strip()
            res = eng.scan_readonly(dl)
            if not res.get("ok"):
                return outcome.failed("usb_repair", res.get("error", "scan failed"))
            return outcome.done("usb_repair", action="plan", plan=eng.build_repair_plan(res))

        return outcome.failed(
            "usb_repair",
            "Destructive repair/recovery operations require explicit confirmation in SETUP → USB REPAIR ENGINE.",
        )
    except Exception as e:
        return outcome.failed("usb_repair", f"USB repair error: {e}")


TOOL = {
    "name": "usb_repair",
    "description": (
        "Detects connected USB flash drives, checks recovery tools, runs read-only "
        "CHKDSK diagnostics, generates risk-annotated repair plans, and reads repair "
        "history. Never formats or modifies drives silently."
    ),
    "brief": "Diagnoses USB/pendrive issues safely (read-only by default).",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "list | diagnose | plan | history | check_tools"},
            "drive": {"type": "STRING", "description": "USB drive letter, e.g. E"},
        },
        "required": ["action"],
    },
    "handler": usb_repair_action,
}
