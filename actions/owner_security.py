"""
actions/owner_security.py — Safe voice interface for Owner Security status & locking.

Connects to the app's shared `OwnerSecurityManager` (`core/owner_security.py`).
SECURITY RULE: Voice commands can ONLY check security status or LOCK MIKEY.
Disabling auth, enrolling/updating voice or face, changing the PIN, unlocking,
or resetting authentication are strictly restricted to SETUP → OWNER SECURITY
and require the Owner PIN or Recovery Key.
"""
from __future__ import annotations

from core import outcome
from core.owner_security import OwnerSecurityManager


def _get_manager(player) -> OwnerSecurityManager:
    if player is not None:
        win = getattr(player, "_win", None)
        mgr = getattr(win, "owner_security", None)
        if mgr is not None:
            return mgr
    return OwnerSecurityManager()


def owner_security_action(parameters: dict, player=None, session_memory=None) -> str:
    try:
        action = str((parameters or {}).get("action") or "status").strip().lower().replace("-", "_").replace(" ", "_")
        mgr = _get_manager(player)

        if action in ("lock", "lock_mikey", "lock_now"):
            mgr.lock("Locked by owner voice command.")
            if player is not None:
                try:
                    player.write_log("SECURITY: MIKEY locked by owner command.")
                    player.show_content(
                        "MIKEY LOCKED",
                        "Owner authentication is required to continue.\nOpen SETUP → OWNER SECURITY to unlock.",
                    )
                except Exception:
                    pass
            return outcome.done("owner_security", action="lock", locked=True, verified=True)

        if action in ("status", "check"):
            st = mgr.get_status()
            if player is not None:
                try:
                    summary = (
                        f"Status: {mgr.status_label()}\n"
                        f"Configured: {'YES' if st.get('configured') else 'NO'}\n"
                        f"Locked: {'YES' if st.get('locked') else 'NO'}\n"
                        f"Voice Enrolled: {'YES' if st.get('voice_enrolled') else 'NO'}\n"
                        f"Face Enrolled: {'YES' if st.get('face_enrolled') else 'NO'}\n"
                        f"Auto Lock: {'ON' if st.get('auto_lock_enabled') else 'OFF'}\n"
                        f"Sensitivity: {str(st.get('sensitivity', 'medium')).upper()}"
                    )
                    player.show_content("OWNER SECURITY", summary)
                except Exception:
                    pass
            return outcome.done("owner_security", action="status", label=mgr.status_label(), **st)

        return outcome.failed(
            "owner_security",
            "Security settings, enrollment, unlocking, and resets cannot be changed by voice. "
            "Open SETUP → OWNER SECURITY and authenticate with your Owner PIN or Recovery Key.",
        )
    except Exception as e:
        return outcome.failed("owner_security", f"security action error: {e}")


TOOL = {
    "name": "owner_security",
    "description": (
        "Checks Owner-Only Security status or locks MIKEY immediately. "
        "Actions: status | lock. Cannot disable authentication, enroll biometrics, "
        "unlock, or reset security by voice — direct the owner to SETUP → OWNER SECURITY."
    ),
    "brief": "Checks owner security status or locks MIKEY.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "One of: status | lock",
            },
        },
        "required": ["action"],
    },
    "handler": owner_security_action,
}
