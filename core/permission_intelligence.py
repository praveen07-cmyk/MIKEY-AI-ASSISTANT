"""
core/permission_intelligence.py — Stage 9: Risk-Based Permission Intelligence.

Classifies actions into LOW / MEDIUM / HIGH risk, enforces Owner Security lock
gates, Emergency Stop, revocable per-action permissions, explicit approval for
high-risk operations, and logs every decision to the Super Vision Action Ledger.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

_POLICY_PATH = Path(__file__).resolve().parent.parent / "memory" / "permission_policy.json"
_LOCK = threading.RLock()

RISK_LOW = "LOW"
RISK_MEDIUM = "MEDIUM"
RISK_HIGH = "HIGH"

_ACTION_RISK_MAP: dict[str, str] = {
    # LOW RISK
    "snapshot": RISK_LOW,
    "read_status": RISK_LOW,
    "check_ram": RISK_LOW,
    "open_app": RISK_LOW,
    "read_file": RISK_LOW,
    "list_files": RISK_LOW,
    "search": RISK_LOW,
    "web_search": RISK_LOW,
    "api_health": RISK_LOW,
    "self_scan": RISK_LOW,
    "music_control": RISK_LOW,
    "active_window": RISK_LOW,
    "browser_read": RISK_LOW,
    "whatsapp_status": RISK_LOW,
    # MEDIUM RISK
    "write_patch": RISK_MEDIUM,
    "edit_isolated": RISK_MEDIUM,
    "write_file": RISK_MEDIUM,
    "create_note": RISK_MEDIUM,
    "add_reminder": RISK_MEDIUM,
    "install_user_dep": RISK_MEDIUM,
    "browser_navigate": RISK_MEDIUM,
    # HIGH RISK (always requires explicit owner approval)
    "send_message": RISK_HIGH,
    "whatsapp_call_place": RISK_HIGH,
    "browser_download": RISK_HIGH,
    "browser_form_submit": RISK_HIGH,
    "apply_live_update": RISK_HIGH,
    "delete_file": RISK_HIGH,
    "install_system_software": RISK_HIGH,
    "modify_system_settings": RISK_HIGH,
    "admin_command": RISK_HIGH,
    "change_owner_security": RISK_HIGH,
    "modify_security_policy": RISK_HIGH,
    "format_drive": RISK_HIGH,
    "diskpart": RISK_HIGH,
    "git_push": RISK_HIGH,
    "force_push": RISK_HIGH,
}

_HIGH_RISK_WORDS = (
    "delete", "remove", "format", "diskpart", "shutdown", "restart",
    "admin", "owner_security", "security_policy", "live_update", "registry",
)


@dataclass
class PermissionDecision:
    allowed: bool
    risk_level: str
    decision: str          # ALLOWED | APPROVAL_REQUIRED | DENIED_EMERGENCY_STOP | DENIED_OWNER_LOCKED | DENIED_REVOKED
    action: str
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


def _load_revoked(policy_path: Optional[Path] = None) -> set[str]:
    p = Path(policy_path) if policy_path else _POLICY_PATH
    if not p.is_file():
        return set()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return {str(x).lower() for x in (raw.get("revoked_actions") or [])}
    except Exception:
        return set()


def _save_revoked(revoked: set[str], policy_path: Optional[Path] = None) -> None:
    p = Path(policy_path) if policy_path else _POLICY_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"revoked_actions": sorted(revoked)}, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def classify_risk(action: str, detail: str = "") -> str:
    key = (action or "").strip().lower()
    if key in _ACTION_RISK_MAP:
        return _ACTION_RISK_MAP[key]
    low = f"{key} {detail}".lower()
    if any(w in low for w in _HIGH_RISK_WORDS):
        return RISK_HIGH
    if any(w in low for w in ("write", "edit", "update", "patch", "install", "move", "copy")):
        return RISK_MEDIUM
    return RISK_LOW


def revoke_permission(action: str, policy_path: Optional[Path] = None) -> dict:
    key = (action or "").strip().lower()
    with _LOCK:
        rev = _load_revoked(policy_path)
        rev.add(key)
        _save_revoked(rev, policy_path)
    return {"ok": True, "revoked": key}


def restore_permission(action: str, policy_path: Optional[Path] = None) -> dict:
    key = (action or "").strip().lower()
    with _LOCK:
        rev = _load_revoked(policy_path)
        rev.discard(key)
        _save_revoked(rev, policy_path)
    return {"ok": True, "restored": key}


def list_revoked_permissions(policy_path: Optional[Path] = None) -> list[str]:
    with _LOCK:
        return sorted(_load_revoked(policy_path))


def evaluate_permission(
    action: str,
    detail: str = "",
    *,
    owner_security=None,
    owner_approved: bool = False,
    log_ledger: bool = True,
    policy_path: Optional[Path] = None,
) -> PermissionDecision:
    """
    Evaluate whether `action` is permitted. Never bypasses Emergency Stop,
    Owner Security lock, revoked permissions, or HIGH-risk owner approval.
    """
    key = (action or "").strip().lower()
    risk = classify_risk(key, detail)

    def _finish(allowed: bool, code: str, reason: str) -> PermissionDecision:
        dec = PermissionDecision(allowed=allowed, risk_level=risk, decision=code, action=key, reason=reason)
        if log_ledger:
            try:
                from core.super_vision import record_action
                record_action(
                    command=f"{key} {detail}".strip()[:160],
                    action=f"perm:{key}",
                    status="SUCCESS" if allowed else "DENIED",
                    verified=True,
                    permission_decision=code,
                    detail=reason if allowed else "",
                    error="" if allowed else reason,
                )
            except Exception:
                pass
        return dec

    # 1. Emergency Stop always wins
    try:
        from core.super_vision import is_emergency_stopped
        if is_emergency_stopped() and key != "resume_automation":
            return _finish(False, "DENIED_EMERGENCY_STOP", "MIKEY Emergency Stop is active.")
    except Exception:
        pass

    # 2. Owner Security lock check
    if owner_security is not None:
        try:
            if owner_security.is_configured() and owner_security.is_locked():
                return _finish(False, "DENIED_OWNER_LOCKED", "Owner Security is locked — owner authentication required.")
        except Exception:
            pass

    # 3. Revocable per-action permissions
    if key in _load_revoked(policy_path):
        return _finish(False, "DENIED_REVOKED", f"Permission for '{key}' has been revoked by the owner.")

    # 4. High-risk actions ALWAYS require explicit owner approval
    if risk == RISK_HIGH and not owner_approved:
        return _finish(False, "APPROVAL_REQUIRED", f"HIGH risk action '{key}' requires explicit owner approval.")

    return _finish(True, "ALLOWED", f"Permitted ({risk} risk" + (", owner approved)." if owner_approved else ")."))
