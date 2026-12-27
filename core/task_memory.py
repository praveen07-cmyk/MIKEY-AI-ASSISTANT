"""
core/task_memory.py — Stage 6: Persistent, Privacy-Safe Task Memory.

Stores project task state atomically in `memory/task_memory.json` so MIKEY can
resume unfinished projects without repeating previously failed attempts.

SECURITY:
- Never stores API keys, passwords, tokens, or sensitive financial data.
- Reuses `core.privacy_shield.scan_text()` on every saved field.
- Provides full inspection and user-controlled deletion controls.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "memory" / "task_memory.json"
_MAX_TASKS = 80
_LOCK = threading.RLock()

_SECRET_RE = re.compile(
    r"(?i)(ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|"
    r"AIza[0-9A-Za-z_\-]{12,}|sk-[A-Za-z0-9_\-]{12,}|"
    r"Bearer\s+\S+|(password|passwd|secret|api[_-]?key)\s*[:=]\s*\S+)"
)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _sanitize(text: str) -> str:
    s = _SECRET_RE.sub("[REDACTED]", str(text or ""))
    try:
        from core.privacy_shield import scan_text
        ps = scan_text(s, source="task_memory")
        if ps.blocked:
            return ps.redacted_text
    except Exception:
        pass
    return s


def _sanitize_list(items: Optional[list]) -> list[str]:
    return [_sanitize(str(x))[:240] for x in (items or [])[:50]]


def _load_all(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_all(path: Path, data: dict[str, dict]) -> None:
    if len(data) > _MAX_TASKS:
        ordered = sorted(data.items(), key=lambda kv: kv[1].get("updated_at", ""))
        data = dict(ordered[-_MAX_TASKS:])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def action_fingerprint(action: str, detail: str = "") -> str:
    return hashlib.sha256(f"{action.strip().lower()}|{detail.strip()[:200]}".encode("utf-8")).hexdigest()[:16]


def save_task(
    *,
    project_name: str,
    project_path: str = "",
    task_id: str = "",
    previous_state: str = "",
    current_progress: str = "",
    successful_actions: Optional[list[str]] = None,
    failed_actions: Optional[list[str]] = None,
    pending_tasks: Optional[list[str]] = None,
    approved_decisions: Optional[list[str]] = None,
    store_path: Optional[Path] = None,
) -> dict:
    """Create or update a persistent project task checkpoint (secret & financial safe)."""
    p = Path(store_path) if store_path else _DEFAULT_PATH
    proj = _sanitize(project_name).strip()[:120]
    if not proj:
        return {"ok": False, "error": "project_name is required."}

    with _LOCK:
        all_tasks = _load_all(p)
        tid = task_id.strip() or f"mem_{uuid.uuid4().hex[:8]}"
        existing = all_tasks.get(tid) or {}

        succ = existing.get("successful_actions", []) + _sanitize_list(successful_actions)
        fail_in = _sanitize_list(failed_actions)
        prev_fails = list(existing.get("failed_actions", []))
        fps = set(existing.get("failed_fingerprints", []))
        for fa in fail_in:
            fp = action_fingerprint(proj, fa)
            prev_fails.append(fa)
            fps.add(fp)

        record = {
            "task_id": tid,
            "project_name": proj,
            "project_path": _sanitize(project_path or existing.get("project_path", ""))[:300],
            "previous_state": _sanitize(previous_state or existing.get("current_progress", ""))[:300],
            "current_progress": _sanitize(current_progress or existing.get("current_progress", ""))[:400],
            "successful_actions": succ[-50:],
            "failed_actions": prev_fails[-50:],
            "failed_fingerprints": sorted(fps)[-80:],
            "pending_tasks": (
                _sanitize_list(pending_tasks) if pending_tasks is not None
                else list(existing.get("pending_tasks", []))
            ),
            "approved_decisions": (
                existing.get("approved_decisions", []) + _sanitize_list(approved_decisions)
            )[-50:],
            "created_at": existing.get("created_at") or _now(),
            "updated_at": _now(),
        }
        all_tasks[tid] = record
        _save_all(p, all_tasks)
        return {"ok": True, "task": record}


def has_failed_before(task_id: str, project_name: str, action_detail: str, store_path: Optional[Path] = None) -> bool:
    p = Path(store_path) if store_path else _DEFAULT_PATH
    with _LOCK:
        rec = _load_all(p).get(task_id)
        if not rec:
            return False
        fp = action_fingerprint(project_name, _sanitize(action_detail)[:240])
        return fp in set(rec.get("failed_fingerprints") or [])


def get_task(task_id: str, store_path: Optional[Path] = None) -> Optional[dict]:
    p = Path(store_path) if store_path else _DEFAULT_PATH
    with _LOCK:
        return _load_all(p).get(task_id)


def list_tasks(project_filter: str = "", store_path: Optional[Path] = None) -> list[dict]:
    p = Path(store_path) if store_path else _DEFAULT_PATH
    q = (project_filter or "").strip().lower()
    with _LOCK:
        items = list(_load_all(p).values())
    if q:
        items = [t for t in items if q in str(t.get("project_name", "")).lower()]
    items.sort(key=lambda t: t.get("updated_at", ""), reverse=True)
    return items


def resume_last_task(project_name: str = "", store_path: Optional[Path] = None) -> Optional[dict]:
    """Retrieve the most recent task (optionally filtered by project name)."""
    items = list_tasks(project_filter=project_name, store_path=store_path)
    return items[0] if items else None


def delete_task(task_id: str, store_path: Optional[Path] = None) -> dict:
    p = Path(store_path) if store_path else _DEFAULT_PATH
    with _LOCK:
        data = _load_all(p)
        if task_id not in data:
            return {"ok": False, "error": f"Task not found: {task_id}"}
        data.pop(task_id)
        _save_all(p, data)
        return {"ok": True, "deleted": task_id}


def clear_all_tasks(store_path: Optional[Path] = None) -> dict:
    p = Path(store_path) if store_path else _DEFAULT_PATH
    with _LOCK:
        if p.is_file():
            p.unlink(missing_ok=True)
        return {"ok": True, "cleared": True}
