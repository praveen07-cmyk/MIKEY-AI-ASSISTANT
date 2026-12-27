"""
actions/storage_ram_booster.py — Voice/tool interface for Storage & RAM Booster.
"""
from __future__ import annotations

from core import outcome
from core.storage_ram_booster import (
    StorageRAMBooster,
    check_readyboost_eligibility,
    inspect_pagefile,
)


def _get_booster(player) -> StorageRAMBooster:
    if player is not None:
        win = getattr(player, "_win", None)
        existing = getattr(win, "storage_ram_booster", None)
        if existing is not None:
            return existing
        return StorageRAMBooster(
            owner_security=getattr(win, "owner_security", None),
            ai_dev_hub=getattr(win, "ai_dev_hub", None),
        )
    return StorageRAMBooster()


def booster_action(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = parameters or {}
        action = str(p.get("action") or "status").strip().lower()
        b = _get_booster(player)

        if action == "status":
            return outcome.done("storage_ram_booster", **b.get_dashboard_status())
        if action == "optimize_ram":
            return outcome.done("storage_ram_booster", **b.optimize_mikey_memory())
        if action == "set_profile":
            res = b.set_profile(str(p.get("profile") or "balanced"))
            return outcome.done("storage_ram_booster", **res) if res.get("ok") else outcome.failed("storage_ram_booster", res.get("error", "failed"))
        if action == "pagefile":
            return outcome.done("storage_ram_booster", **inspect_pagefile())
        if action == "readyboost":
            return outcome.done("storage_ram_booster", **check_readyboost_eligibility())
        if action == "init_workspace":
            res = b.init_usb_workspace(str(p.get("drive") or ""))
            return outcome.done("storage_ram_booster", **res) if res.get("ok") else outcome.failed("storage_ram_booster", res.get("error", "failed"))
        if action == "clean_temp":
            return outcome.done("storage_ram_booster", **b.clean_safe_temp(str(p.get("drive") or "")))
        return outcome.failed("storage_ram_booster", f"Unknown action: {action}")
    except Exception as e:
        return outcome.failed("storage_ram_booster", f"Booster error: {e}")


TOOL = {
    "name": "storage_ram_booster",
    "description": (
        "Monitors real RAM/CPU/USB stats, safely optimizes MIKEY's own memory, "
        "switches performance profiles (balanced/turbo/memory_saver/usb_storage/rescue), "
        "inspects Windows pagefile (read-only), checks ReadyBoost eligibility, and "
        "manages the healthy USB workspace."
    ),
    "brief": "Real RAM optimizer and USB storage workspace manager.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "status | optimize_ram | set_profile | pagefile | readyboost | init_workspace | clean_temp"},
            "profile": {"type": "STRING", "description": "balanced | turbo | memory_saver | usb_storage | rescue"},
            "drive": {"type": "STRING", "description": "USB drive letter, e.g. E"},
        },
        "required": ["action"],
    },
    "handler": booster_action,
}
