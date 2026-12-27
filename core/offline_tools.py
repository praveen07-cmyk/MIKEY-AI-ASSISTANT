"""
core/offline_tools.py — Real Local Offline Productivity & Windows Tools.

Works 100% offline with zero network calls and zero USB E: access:
- Local Notes (create, list, search, delete) — Privacy Shield protected
- Local Reminders (add, list, due, complete, delete)
- Safe Local File Management (workspace-scoped, blocks sensitive files)
- Windows Settings Shortcuts (`ms-settings:*`) — non-destructive
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from core.mcp_manager import validate_filesystem_access

_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_NOTES_PATH = _ROOT / "memory" / "offline_notes.json"
_DEFAULT_REMINDERS_PATH = _ROOT / "memory" / "offline_reminders.json"

WINDOWS_SETTINGS_URIS: dict[str, str] = {
    "settings": "ms-settings:",
    "display": "ms-settings:display",
    "sound": "ms-settings:sound",
    "wifi": "ms-settings:network-wifi",
    "network": "ms-settings:network-status",
    "bluetooth": "ms-settings:bluetooth",
    "battery": "ms-settings:batterysaver",
    "power": "ms-settings:powersleep",
    "storage": "ms-settings:storagesense",
    "apps": "ms-settings:appsfeatures",
    "privacy": "ms-settings:privacy",
    "update": "ms-settings:windowsupdate",
}


def _check_privacy(text: str, source: str) -> Optional[str]:
    """Block sensitive financial/banking info locally before storing anything."""
    try:
        from core.privacy_shield import scan_text
        res = scan_text(text, source=source)
        if res.blocked:
            return res.alert
    except Exception:
        pass
    return None


def _load_json_list(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_json_list(path: Path, items: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, indent=2), encoding="utf-8")


# ── Notes ────────────────────────────────────────────────────────────────────

def create_note(title: str, content: str, notes_path: Optional[Path] = None) -> dict:
    p = Path(notes_path) if notes_path else _DEFAULT_NOTES_PATH
    title_c = (title or "Untitled Note").strip()[:120]
    body_c = (content or "").strip()
    if not body_c:
        return {"ok": False, "error": "Note content cannot be empty."}
    blocked = _check_privacy(f"{title_c}\n{body_c}", "offline_notes")
    if blocked:
        return {"ok": False, "error": blocked}
    notes = _load_json_list(p)
    note = {
        "id": f"note_{int(time.time() * 1000)}",
        "title": title_c,
        "content": body_c,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    notes.append(note)
    _save_json_list(p, notes)
    return {"ok": True, "note": note}


def list_notes(query: str = "", notes_path: Optional[Path] = None) -> dict:
    p = Path(notes_path) if notes_path else _DEFAULT_NOTES_PATH
    notes = _load_json_list(p)
    q = (query or "").strip().lower()
    if q:
        notes = [n for n in notes if q in str(n.get("title", "")).lower() or q in str(n.get("content", "")).lower()]
    return {"ok": True, "count": len(notes), "notes": list(reversed(notes))}


def delete_note(note_id: str, notes_path: Optional[Path] = None) -> dict:
    p = Path(notes_path) if notes_path else _DEFAULT_NOTES_PATH
    notes = _load_json_list(p)
    new_notes = [n for n in notes if n.get("id") != note_id]
    if len(new_notes) == len(notes):
        return {"ok": False, "error": f"Note not found: {note_id}"}
    _save_json_list(p, new_notes)
    return {"ok": True, "deleted": note_id}


# ── Reminders & Scheduled Local Tasks ────────────────────────────────────────

def add_reminder(text: str, due_at: str = "", reminders_path: Optional[Path] = None) -> dict:
    p = Path(reminders_path) if reminders_path else _DEFAULT_REMINDERS_PATH
    msg = (text or "").strip()
    if not msg:
        return {"ok": False, "error": "Reminder text cannot be empty."}
    blocked = _check_privacy(msg, "offline_reminders")
    if blocked:
        return {"ok": False, "error": blocked}
    items = _load_json_list(p)
    rem = {
        "id": f"rem_{int(time.time() * 1000)}",
        "text": msg,
        "due_at": (due_at or "").strip(),
        "done": False,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    items.append(rem)
    _save_json_list(p, items)
    return {"ok": True, "reminder": rem}


def list_reminders(include_done: bool = False, reminders_path: Optional[Path] = None) -> dict:
    p = Path(reminders_path) if reminders_path else _DEFAULT_REMINDERS_PATH
    items = _load_json_list(p)
    if not include_done:
        items = [r for r in items if not r.get("done")]
    return {"ok": True, "count": len(items), "reminders": items}


def complete_reminder(rem_id: str, reminders_path: Optional[Path] = None) -> dict:
    p = Path(reminders_path) if reminders_path else _DEFAULT_REMINDERS_PATH
    items = _load_json_list(p)
    found = False
    for r in items:
        if r.get("id") == rem_id:
            r["done"] = True
            r["completed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            found = True
            break
    if not found:
        return {"ok": False, "error": f"Reminder not found: {rem_id}"}
    _save_json_list(p, items)
    return {"ok": True, "completed": rem_id}


# ── Safe Local File Management (Workspace-Scoped) ────────────────────────────

def list_local_files(rel_dir: str = "", workspace: Optional[Path] = None) -> dict:
    ws = Path(workspace).resolve() if workspace else _ROOT.resolve()
    target = (ws / rel_dir).resolve()
    ok, msg = validate_filesystem_access(target, allowed_roots=[ws])
    if not ok:
        return {"ok": False, "error": msg}
    if not target.is_dir():
        return {"ok": False, "error": f"Directory not found: {rel_dir or '.'}"}
    entries = []
    for item in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:100]:
        allowed, _ = validate_filesystem_access(item, allowed_roots=[ws])
        if not allowed:
            continue
        entries.append({
            "name": item.name,
            "type": "dir" if item.is_dir() else "file",
            "size": 0 if item.is_dir() else item.stat().st_size,
        })
    return {"ok": True, "dir": str(target), "entries": entries}


def read_local_file(rel_path: str, workspace: Optional[Path] = None, max_chars: int = 8000) -> dict:
    ws = Path(workspace).resolve() if workspace else _ROOT.resolve()
    target = (ws / rel_path).resolve()
    ok, msg = validate_filesystem_access(target, allowed_roots=[ws])
    if not ok:
        return {"ok": False, "error": msg}
    if not target.is_file():
        return {"ok": False, "error": f"File not found: {rel_path}"}
    txt = target.read_text(encoding="utf-8", errors="replace")[:max_chars]
    blocked = _check_privacy(txt, "offline_file_read")
    if blocked:
        return {"ok": False, "error": blocked}
    return {"ok": True, "path": str(target), "content": txt}


def write_local_file(rel_path: str, content: str, workspace: Optional[Path] = None) -> dict:
    ws = Path(workspace).resolve() if workspace else _ROOT.resolve()
    target = (ws / rel_path).resolve()
    ok, msg = validate_filesystem_access(target, allowed_roots=[ws])
    if not ok:
        return {"ok": False, "error": msg}
    blocked = _check_privacy(content, "offline_file_write")
    if blocked:
        return {"ok": False, "error": blocked}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return {"ok": True, "path": str(target), "bytes": len(content.encode("utf-8"))}


# ── Windows Automation Allowlist & Safety Gate ──────────────────────────────

SAFE_ALLOWED_APPS: dict[str, str] = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "explorer": "explorer.exe",
    "paint": "mspaint.exe",
    "taskmgr": "taskmgr.exe",
    "settings": "ms-settings:",
}

DESTRUCTIVE_KEYWORDS: tuple[str, ...] = (
    "format", "del ", "rm ", "rmdir", "remove-item", "shutdown", "restart",
    "diskpart", "reg delete", "stop-process", "taskkill", "cipher /w",
)


import re as _re

_DESTRUCTIVE_RE = _re.compile(
    r"(?i)\b(format|del|rm|rmdir|remove-item|shutdown|restart|diskpart|stop-process|taskkill)\b"
    r"|reg\s+delete|cipher\s+/w"
)


def is_action_destructive(text: str) -> bool:
    return bool(_DESTRUCTIVE_RE.search(str(text or "")))


def launch_allowed_app(app_name: str, require_owner_unlocked: bool = False, owner_security=None) -> dict:
    """
    Launch only allowlisted safe Windows applications (shell=False, no arbitrary commands).
    Respects Owner Security when provided.
    """
    if require_owner_unlocked or (owner_security is not None and owner_security.is_locked()):
        if owner_security is not None and owner_security.is_locked():
            return {"ok": False, "error": "Access denied. Unlock MIKEY Owner Security first."}
    key = (app_name or "").strip().lower()
    target = SAFE_ALLOWED_APPS.get(key)
    if not target:
        return {
            "ok": False,
            "error": f"Blocked: '{app_name}' is not in the safe Windows automation allowlist.",
            "allowed": sorted(SAFE_ALLOWED_APPS),
        }
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows app launching is only supported on Windows."}
    try:
        if target.endswith(":"):
            os.startfile(target)  # type: ignore[attr-defined]
            return {"ok": True, "app": key, "target": target, "method": "uri"}
        proc = subprocess.Popen(
            [target],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return {"ok": True, "app": key, "target": target, "pid": proc.pid, "method": "argv"}
    except Exception as e:
        return {"ok": False, "app": key, "error": str(e)}


# ── Windows Settings Control (Safe Shortcuts) ────────────────────────────────

def open_windows_setting(section: str = "settings") -> dict:
    key = (section or "settings").strip().lower()
    uri = WINDOWS_SETTINGS_URIS.get(key)
    if not uri:
        return {"ok": False, "error": f"Unknown Windows settings section: {key}", "available": sorted(WINDOWS_SETTINGS_URIS)}
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows settings control is only supported on Windows."}
    try:
        os.startfile(uri)  # type: ignore[attr-defined]
        return {"ok": True, "section": key, "uri": uri}
    except Exception as e:
        return {"ok": False, "error": str(e)}
