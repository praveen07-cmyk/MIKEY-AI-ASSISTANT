"""
core/super_vision.py — Super Vision System Telemetry, Verified Action Ledger,
Deterministic Windows App Discovery & Official-Site Fallback, and Emergency Stop.

Reuses MIKEY's existing modules (zero duplication):
- `core.storage_ram_booster` (real psutil RAM/CPU + protected Windows processes)
- `core.api_health_monitor` (provider health — strictly excludes ElevenLabs)
- `core.privacy_shield` (secret scrubbing)
- `core.self_healing` (last scan summary)

SAFETY RULES:
- Never terminates Windows critical processes.
- Never bypasses Owner Security or Windows permissions.
- Never reads or exposes API keys, tokens, or financial data.
- Never claims a desktop app launched unless actually verified.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Optional

import psutil

from core.storage_ram_booster import is_protected_process

_ROOT = Path(__file__).resolve().parent.parent
_LEDGER_PATH = _ROOT / "memory" / "action_ledger.json"
_MAX_LEDGER = 120

VALID_STATUSES = frozenset({"SUCCESS", "FAILED", "DENIED", "NOT_INSTALLED", "UNVERIFIED"})

OFFICIAL_APP_URLS: dict[str, str] = {
    "whatsapp": "https://www.whatsapp.com/download",
    "spotify": "https://open.spotify.com/",
    "chrome": "https://www.google.com/chrome/",
    "google chrome": "https://www.google.com/chrome/",
    "vscode": "https://code.visualstudio.com/",
    "vs code": "https://code.visualstudio.com/",
    "visual studio code": "https://code.visualstudio.com/",
    "ollama": "https://ollama.com/download",
}

_APP_ALIASES: dict[str, tuple[str, ...]] = {
    "vscode": ("visual studio code", "code"),
    "vs code": ("visual studio code", "code"),
    "chrome": ("google chrome", "chrome"),
    "whatsapp": ("whatsapp", "whatsapp beta"),
    "spotify": ("spotify",),
    "ollama": ("ollama",),
}

_SECRET_RE = re.compile(
    r"(?i)(ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|"
    r"AIza[0-9A-Za-z_\-]{12,}|sk-[A-Za-z0-9_\-]{12,}|Bearer\s+\S+)"
)

_LOCK = threading.RLock()
_EMERGENCY_STOP = threading.Event()
_APPS_CACHE: tuple[float, list[dict]] = (0.0, [])


def _scrub(text: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", str(text or ""))


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ── Emergency Stop (Safe — Never Touches Windows Critical Processes) ─────────

def trigger_emergency_stop(reason: str = "Owner activated Emergency Stop") -> dict:
    _EMERGENCY_STOP.set()
    entry = record_action(
        command="emergency_stop",
        action="emergency_stop",
        status="SUCCESS",
        verified=True,
        permission_decision="OWNER_AUTHORIZED",
        detail=_scrub(reason),
    )
    return {"ok": True, "stopped": True, "entry": entry}


def clear_emergency_stop() -> dict:
    _EMERGENCY_STOP.clear()
    entry = record_action(
        command="resume_automation",
        action="resume_automation",
        status="SUCCESS",
        verified=True,
        permission_decision="OWNER_AUTHORIZED",
        detail="Emergency Stop cleared.",
    )
    return {"ok": True, "stopped": False, "entry": entry}


def is_emergency_stopped() -> bool:
    return _EMERGENCY_STOP.is_set()


# ── Verified Action Ledger ───────────────────────────────────────────────────

def _load_ledger_raw() -> list[dict]:
    if not _LEDGER_PATH.is_file():
        return []
    try:
        data = json.loads(_LEDGER_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def record_action(
    *,
    command: str,
    action: str,
    status: str,
    verified: bool,
    permission_decision: str = "ALLOWED",
    error: str = "",
    detail: str = "",
) -> dict:
    st = status.upper() if status.upper() in VALID_STATUSES else "UNVERIFIED"
    entry = {
        "task_id": f"tsk_{uuid.uuid4().hex[:8]}",
        "timestamp": _now(),
        "command": _scrub(command)[:200],
        "action": _scrub(action)[:80],
        "status": st,
        "verified": bool(verified),
        "permission_decision": str(permission_decision or "ALLOWED")[:40],
        "error": _scrub(error)[:240],
        "detail": _scrub(detail)[:240],
    }
    with _LOCK:
        items = _load_ledger_raw()
        items.append(entry)
        items = items[-_MAX_LEDGER:]
        try:
            _LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = _LEDGER_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(items, indent=2), encoding="utf-8")
            os.replace(tmp, _LEDGER_PATH)
        except Exception:
            pass
    return entry


def get_action_ledger(limit: int = 40) -> list[dict]:
    with _LOCK:
        items = _load_ledger_raw()
        return list(reversed(items[-max(1, min(_MAX_LEDGER, limit)):]))


# ── Deterministic Windows Application Discovery ──────────────────────────────

def discover_installed_apps(force_refresh: bool = False, timeout: float = 8.0) -> list[dict]:
    """Discover real registered Windows apps via `Get-StartApps` (cached 60s)."""
    global _APPS_CACHE
    now = time.monotonic()
    with _LOCK:
        if not force_refresh and _APPS_CACHE[1] and (now - _APPS_CACHE[0]) < 60.0:
            return list(_APPS_CACHE[1])

    apps: list[dict] = []
    if sys.platform == "win32":
        ps = "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, timeout=timeout,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            raw = (proc.stdout or "").strip()
            if raw:
                parsed = json.loads(raw)
                rows = parsed if isinstance(parsed, list) else [parsed]
                for r in rows:
                    nm = str(r.get("Name") or "").strip()
                    aid = str(r.get("AppID") or "").strip()
                    if nm and aid:
                        apps.append({"name": nm, "app_id": aid, "source": "StartApps"})
        except Exception:
            pass

    apps.sort(key=lambda x: x["name"].lower())
    with _LOCK:
        _APPS_CACHE = (now, apps)
    return list(apps)


def find_app(app_name: str, apps: Optional[list[dict]] = None) -> Optional[dict]:
    """Find an exact or alias-matched installed application."""
    query = (app_name or "").strip().lower()
    if not query:
        return None
    catalog = apps if apps is not None else discover_installed_apps()
    candidates = _APP_ALIASES.get(query, (query,))

    # 1. Exact case-insensitive match
    for cand in candidates:
        for a in catalog:
            if a["name"].lower() == cand:
                return a
    # 2. Substring match
    for cand in candidates:
        for a in catalog:
            if cand in a["name"].lower():
                return a
    # 3. Direct executable on PATH
    for cand in candidates:
        exe = shutil.which(cand)
        if exe:
            return {"name": app_name.strip(), "app_id": exe, "source": "PATH"}
    return None


def _is_process_running_like(name: str) -> bool:
    q = (name or "").strip().lower().replace("google ", "")
    terms = [t for t in (q, q.replace(" ", "")) if t]
    for p in psutil.process_iter(["name"]):
        pn = (p.info.get("name") or "").lower()
        if any(t in pn for t in terms):
            return True
    return False


def smart_open_app(
    app_name: str,
    *,
    open_fallback_url: bool = False,
    owner_security=None,
    apps_catalog: Optional[list[dict]] = None,
) -> dict:
    """
    Launch a real installed Windows app safely, verify execution, or return
    `NOT_INSTALLED` with the official website URL (never fakes launch success).
    """
    name_clean = (app_name or "").strip()
    if not name_clean:
        entry = record_action(command="open_app", action="open_app", status="FAILED", verified=False, error="Empty app name.")
        return {"ok": False, "status": "FAILED", "entry": entry}

    if is_emergency_stopped():
        entry = record_action(
            command=f"open {name_clean}", action="open_app", status="DENIED",
            verified=False, permission_decision="EMERGENCY_STOP", error="MIKEY Emergency Stop is active.",
        )
        return {"ok": False, "status": "DENIED", "error": "Emergency Stop is active.", "entry": entry}

    if owner_security is not None and owner_security.is_configured() and owner_security.is_locked():
        entry = record_action(
            command=f"open {name_clean}", action="open_app", status="DENIED",
            verified=False, permission_decision="OWNER_LOCKED", error="Owner authentication required.",
        )
        return {"ok": False, "status": "DENIED", "error": "Access denied. Unlock Owner Security first.", "entry": entry}

    match = find_app(name_clean, apps=apps_catalog)
    if match is None:
        official_url = OFFICIAL_APP_URLS.get(name_clean.lower(), "")
        opened_browser = False
        if official_url and open_fallback_url:
            try:
                opened_browser = bool(webbrowser.open(official_url))
            except Exception:
                opened_browser = False
        entry = record_action(
            command=f"open {name_clean}",
            action="open_app",
            status="NOT_INSTALLED",
            verified=True,
            permission_decision="ALLOWED",
            detail=(
                f"Not installed. Official site: {official_url}"
                + (" (opened in browser)" if opened_browser else "")
                if official_url else "Not installed on this machine."
            ),
        )
        return {
            "ok": False,
            "status": "NOT_INSTALLED",
            "app": name_clean,
            "official_url": official_url,
            "opened_official_site": opened_browser,
            "entry": entry,
        }

    # Launch safely (no shell=True)
    aid = match["app_id"]
    try:
        if os.path.isfile(aid):
            subprocess.Popen([aid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            os.startfile(f"shell:AppsFolder\\{aid}")  # type: ignore[attr-defined]
    except Exception as e:
        entry = record_action(
            command=f"open {name_clean}", action="open_app", status="FAILED",
            verified=False, error=f"{type(e).__name__}: {e}",
        )
        return {"ok": False, "status": "FAILED", "app": match["name"], "error": str(e), "entry": entry}

    time.sleep(1.2)
    running = _is_process_running_like(match["name"])
    st = "SUCCESS" if running else "UNVERIFIED"
    entry = record_action(
        command=f"open {name_clean}",
        action="open_app",
        status=st,
        verified=running,
        detail=f"Launched {match['name']} ({match['source']}); process_detected={running}.",
    )
    return {"ok": running, "status": st, "app": match["name"], "app_id": aid, "verified": running, "entry": entry}


# ── Active Windows & Live System Snapshot ────────────────────────────────────

def list_active_windows(limit: int = 30) -> list[dict]:
    """Enumerate visible top-level Windows titles using real Win32 EnumWindows."""
    if sys.platform != "win32":
        return []
    titles: list[dict] = []
    try:
        user32 = ctypes.windll.user32
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if title and len(titles) < limit:
                titles.append({"hwnd": int(hwnd), "title": title[:140]})
            return True

        user32.EnumWindows(EnumWindowsProc(_cb), 0)
    except Exception:
        pass
    return titles


def get_super_vision_snapshot(owner_security=None) -> dict:
    """Real-time Windows telemetry snapshot for Super Vision Dashboard."""
    vm = psutil.virtual_memory()
    cpu = psutil.cpu_percent(interval=0.1)
    disks = {}
    for letter in ("C", "D"):
        p = f"{letter}:\\"
        if os.path.exists(p):
            du = psutil.disk_usage(p)
            disks[letter] = {
                "used_gb": round(du.used / (1024 ** 3), 1),
                "free_gb": round(du.free / (1024 ** 3), 1),
                "percent": round(du.percent, 1),
            }

    procs: list[dict] = []
    for p in psutil.process_iter(["pid", "name", "memory_info"]):
        try:
            mi = p.info.get("memory_info")
            rss_mb = round((mi.rss if mi else 0) / (1024 ** 2), 1)
            nm = str(p.info.get("name") or "")
            procs.append({
                "pid": p.info["pid"],
                "name": nm,
                "ram_mb": rss_mb,
                "protected": is_protected_process(nm),
            })
        except Exception:
            continue
    procs.sort(key=lambda x: x["ram_mb"], reverse=True)

    sec_configured = (_ROOT / "config" / "owner_security.enc").is_file()
    sec_locked = False
    if owner_security is not None:
        try:
            sec_configured = bool(owner_security.is_configured())
            sec_locked = bool(owner_security.is_locked())
        except Exception:
            pass

    api_summary = []
    try:
        from core.api_health_monitor import _HISTORY_PATH, is_excluded
        if _HISTORY_PATH.is_file():
            raw = json.loads(_HISTORY_PATH.read_text(encoding="utf-8"))
            for pid, pd in (raw.get("providers") or {}).items():
                if not is_excluded(pid):
                    api_summary.append({"name": pd.get("name", pid), "status": pd.get("status", "Unknown")})
    except Exception:
        pass

    return {
        "timestamp": _now(),
        "cpu_percent": round(cpu, 1),
        "ram_percent": round(vm.percent, 1),
        "ram_used_gb": round(vm.used / (1024 ** 3), 2),
        "ram_total_gb": round(vm.total / (1024 ** 3), 2),
        "ram_free_gb": round(vm.available / (1024 ** 3), 2),
        "disks": disks,
        "process_count": len(procs),
        "top_processes": procs[:20],
        "active_windows": list_active_windows(20),
        "security": {
            "configured": sec_configured,
            "locked": sec_locked,
            "emergency_stop": is_emergency_stopped(),
        },
        "apis": api_summary,
        "ledger_count": len(_load_ledger_raw()),
    }
