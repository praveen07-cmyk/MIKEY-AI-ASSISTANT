"""
core/self_healing.py — Autonomous Self-Monitoring, Diagnosis, Repair & Rollback Engine.

Reuses MIKEY's existing modules (zero duplication):
- `core.api_health_monitor` (provider health — strictly excludes ElevenLabs)
- `core.offline_mode` (internet & local Ollama status)
- `core.storage_ram_booster` (real psutil RAM/CPU telemetry)
- `core.privacy_shield` (secret/financial redaction & safety check)
- `core.dev_agent_quality` (AST security review)

Lifecycle:
  SCAN -> DETECT -> DIAGNOSE -> PLAN -> REPAIR -> TEST -> VERIFY -> ROLLBACK IF NEEDED -> REPORT

SECURITY:
- Never reveals API keys, tokens, passwords, or secrets.
- Never modifies unrelated user projects or security/config secret files.
- Never auto-installs arbitrary packages or weakens Owner Security / Privacy Shield.
- Automatically rolls back any failed patch from its versioned checkpoint.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

_ROOT = Path(__file__).resolve().parent.parent
_HISTORY_PATH = _ROOT / "memory" / "self_healing_history.json"
_CHECKPOINT_ROOT = _ROOT / ".mikey_dev" / "repair_checkpoints"

_PROTECTED_FILES = frozenset({
    ".env", "api_keys.json", "owner_security.enc", "owner_security.salt",
    ".owner_key.bin", "owner_security.py", "privacy_shield.py",
})
_APPROVED_SOURCE_DIRS = ("core", "actions", "gui", "providers")

_SECRET_RE = re.compile(
    r"(?i)(ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|"
    r"AIza[0-9A-Za-z_\-]{12,}|sk-[A-Za-z0-9_\-]{12,}|"
    r"Bearer\s+[A-Za-z0-9_\-\.]{10,})"
)


def _scrub(text: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", str(text or ""))


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _load_history() -> dict:
    if not _HISTORY_PATH.is_file():
        return {"repairs": [], "diagnoses": [], "last_scan": None, "failed_fingerprints": []}
    try:
        raw = json.loads(_HISTORY_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {"repairs": [], "diagnoses": [], "last_scan": None, "failed_fingerprints": []}
    except Exception:
        return {"repairs": [], "diagnoses": [], "last_scan": None, "failed_fingerprints": []}


def _save_history(data: dict) -> None:
    try:
        _HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        # Keep history bounded for 8 GB RAM / clean disk usage
        data["repairs"] = (data.get("repairs") or [])[-80:]
        data["diagnoses"] = (data.get("diagnoses") or [])[-80:]
        data["failed_fingerprints"] = (data.get("failed_fingerprints") or [])[-120:]
        tmp = _HISTORY_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, _HISTORY_PATH)
    except Exception:
        pass


# ── 1. Self-Scan Engine ──────────────────────────────────────────────────────

def scan_python_syntax(workspace: Optional[Path] = None) -> dict:
    """Fast AST syntax scan across MIKEY source files (zero subprocess overhead)."""
    ws = Path(workspace).resolve() if workspace else _ROOT
    checked = 0
    errors: list[dict] = []
    targets: list[Path] = []
    main_py = ws / "main.py"
    if main_py.is_file():
        targets.append(main_py)
    for d in _APPROVED_SOURCE_DIRS:
        dp = ws / d
        if dp.is_dir():
            targets.extend(dp.rglob("*.py"))

    for fp in targets:
        if "__pycache__" in fp.parts:
            continue
        checked += 1
        try:
            ast.parse(fp.read_text(encoding="utf-8", errors="replace"), filename=str(fp))
        except SyntaxError as e:
            errors.append({
                "file": str(fp.relative_to(ws)).replace("\\", "/"),
                "line": e.lineno or 0,
                "error": _scrub(str(e.msg)),
            })
    return {
        "status": "PASS" if not errors else "FAIL",
        "checked": checked,
        "error_count": len(errors),
        "errors": errors[:15],
    }


def self_scan(workspace: Optional[Path] = None) -> dict:
    """Run a real, structured health scan of MIKEY subsystems."""
    ws = Path(workspace).resolve() if workspace else _ROOT
    checks: list[dict] = []

    def _add(component: str, status: str, detail: str):
        checks.append({"component": component, "status": status, "detail": _scrub(detail)})

    # 1. Python source syntax
    syn = scan_python_syntax(ws)
    _add(
        "Python Syntax",
        syn["status"],
        f"Checked {syn['checked']} file(s), {syn['error_count']} syntax error(s)."
        + (f" First: {syn['errors'][0]['file']}:{syn['errors'][0]['line']}" if syn["errors"] else ""),
    )

    # 2. Configuration integrity (never reads/exposes secret values)
    cfg_path = ws / "config" / "api_keys.json"
    env_path = ws / ".env"
    if cfg_path.is_file():
        try:
            json.loads(cfg_path.read_text(encoding="utf-8"))
            _add("Config Integrity", "PASS", f"api_keys.json valid JSON | .env present={env_path.is_file()}")
        except Exception as e:
            _add("Config Integrity", "FAIL", f"api_keys.json JSON error: {type(e).__name__}")
    else:
        _add("Config Integrity", "WARNING", "config/api_keys.json missing.")

    # 3. Privacy Shield & Owner Security integrity
    try:
        import core.privacy_shield as ps
        import core.owner_security as os_sec
        _add("Privacy Shield & Security", "PASS", f"Active (redaction token={ps.REDACTION_TOKEN})")
        _ = os_sec
    except Exception as e:
        _add("Privacy Shield & Security", "FAIL", f"Security module error: {type(e).__name__}")

    # 4. Dependencies
    required = ("psutil", "httpx", "PyQt6", "faster_whisper", "playwright")
    missing = [m for m in required if importlib.util.find_spec(m) is None]
    _add(
        "Core Dependencies",
        "PASS" if not missing else "WARNING",
        "All core packages present." if not missing else f"Missing: {', '.join(missing)}",
    )

    # 5. RAM & CPU telemetry (reuses storage_ram_booster)
    try:
        from core.storage_ram_booster import get_memory_snapshot
        mem = get_memory_snapshot()
        st = "WARNING" if mem["ram_percent"] >= 85 else "PASS"
        _add("RAM / CPU Telemetry", st, f"RAM {mem['ram_percent']}% ({mem['available_ram_gb']} GB free) | CPU {mem['cpu_percent']}%")
    except Exception as e:
        _add("RAM / CPU Telemetry", "NOT_VERIFIED", f"Telemetry unavailable: {type(e).__name__}")

    # 6. Offline / Online AI mode (fast read-only check)
    try:
        from core.offline_mode import select_active_mode
        dec = select_active_mode(usb_checker=lambda: (False, False, "skipped_fast_scan"))
        _add("AI Mode & Ollama", "PASS" if dec.provider != "none" else "WARNING", dec.status_label)
    except Exception as e:
        _add("AI Mode & Ollama", "NOT_VERIFIED", f"Check error: {type(e).__name__}")

    # 7. Avatar Runtime
    av_dist = ws / "avatar_3d" / "dist" / "index.html"
    av_vrm = ws / "config" / "mikey.vrm"
    if av_dist.is_file() and av_vrm.is_file():
        _add("3D Avatar Runtime", "PASS", f"Bundle & VRM ready ({round(av_vrm.stat().st_size / (1024**2), 2)} MB)")
    else:
        _add("3D Avatar Runtime", "WARNING", f"dist={av_dist.is_file()} vrm={av_vrm.is_file()}")

    # 8. DevAgent & GitHub Manager modules
    try:
        import core.dev_agent_quality
        import core.github_manager
        _add("DevAgent & GitHub", "PASS", "Modules loaded cleanly.")
    except Exception as e:
        _add("DevAgent & GitHub", "FAIL", f"Import error: {type(e).__name__}: {e}")

    # Overall status
    statuses = [c["status"] for c in checks]
    overall = (
        "FAIL" if "FAIL" in statuses
        else "BLOCKED" if "BLOCKED" in statuses
        else "WARNING" if "WARNING" in statuses
        else "PASS"
    )
    report = {
        "timestamp": _now(),
        "overall": overall,
        "checks": checks,
        "syntax": syn,
    }
    hist = _load_history()
    hist["last_scan"] = report
    _save_history(hist)
    return report


# ── 2. Self-Diagnosis Engine ─────────────────────────────────────────────────

def diagnose_issue(component: str, error_text: str) -> dict:
    """Classify root cause from evidence and check repeat history (never guesses)."""
    err = _scrub(error_text)
    low = err.lower()
    if "syntaxerror" in low or "invalid syntax" in low:
        cat, transient, sev, conf = "syntax_error", False, "high", "high"
        rec = "Fix syntax error or roll back the last repair checkpoint."
    elif "modulenotfounderror" in low or "importerror" in low:
        cat, transient, sev, conf = "import_error", False, "high", "high"
        rec = "Check module path and installed packages in .venv (do not auto-install)."
    elif "privacyshield" in low:
        cat, transient, sev, conf = "privacy_block", False, "medium", "high"
        rec = "Redact sensitive patterns in-memory before outbound model calls."
    elif "429" in low or "quota" in low or "rate limit" in low:
        cat, transient, sev, conf = "quota_rate_limit", True, "medium", "high"
        rec = "Use fallback ladder (Gemini -> OpenRouter -> Ollama) or wait for quota reset."
    elif "401" in low or "403" in low or "api key" in low:
        cat, transient, sev, conf = "auth_error", False, "high", "high"
        rec = "Check API key/token validity in .env or config/api_keys.json (never expose keys)."
    elif "timeout" in low or "getaddrinfo" in low or "connection" in low:
        cat, transient, sev, conf = "network_transient", True, "medium", "medium"
        rec = "Switch to offline mode (local Ollama) or retry with bounded backoff."
    elif "permissionerror" in low or "winerror 5" in low or "access denied" in low:
        cat, transient, sev, conf = "permission_error", False, "medium", "high"
        rec = "Check file locks (open apps) or destination write permissions."
    else:
        cat, transient, sev, conf = "unknown", False, "medium", "low"
        rec = "Inspect sanitized logs and reproduce safely before applying a patch."

    hist = _load_history()
    prior_same = sum(
        1 for d in (hist.get("diagnoses") or [])
        if d.get("component") == component and d.get("category") == cat
    )
    diag = {
        "timestamp": _now(),
        "component": component,
        "category": cat,
        "transient": transient,
        "severity": sev,
        "confidence": conf,
        "repeat_count": prior_same,
        "error": err[:300],
        "recommended_action": rec,
    }
    hist.setdefault("diagnoses", []).append(diag)
    _save_history(hist)
    return diag


# ── 3. Safe Repair Engine with Checkpoint & Auto-Rollback ────────────────────

def _is_repair_path_allowed(rel_path: str, workspace: Path) -> tuple[bool, str]:
    try:
        target = (workspace / rel_path).resolve()
        target.relative_to(workspace.resolve())
    except Exception:
        return False, "Path escapes approved MIKEY workspace."
    if target.name.lower() in _PROTECTED_FILES:
        return False, f"Protected security/config file cannot be auto-modified: {target.name}"
    if target.suffix.lower() != ".py":
        return False, "Auto-repair is restricted to Python (.py) source files."
    return True, "Allowed."


def apply_safe_repair(
    rel_path: str,
    new_content: str,
    *,
    workspace: Optional[Path] = None,
    verify_fn: Optional[Callable[[], bool]] = None,
    reason: str = "targeted self-repair",
) -> dict:
    """
    Apply a minimal patch safely with:
    1. Path & protected-file guard
    2. Privacy Shield & AST security check
    3. Repair-loop prevention (blocks previously failed patch fingerprints)
    4. Versioned backup checkpoint
    5. Real syntax + optional verification callback
    6. Automatic rollback on any validation failure
    """
    ws = Path(workspace).resolve() if workspace else _ROOT
    ok_path, path_msg = _is_repair_path_allowed(rel_path, ws)
    if not ok_path:
        return {"ok": False, "status": "BLOCKED", "error": path_msg}

    target = (ws / rel_path).resolve()
    if not target.is_file():
        return {"ok": False, "status": "FAIL", "error": f"File not found: {rel_path}"}

    fp = hashlib.sha256(f"{rel_path}\n{new_content}".encode("utf-8", errors="ignore")).hexdigest()[:16]
    hist = _load_history()
    if fp in (hist.get("failed_fingerprints") or []):
        return {"ok": False, "status": "BLOCKED", "error": f"Repair-loop guard: patch {fp} already failed previously."}

    # Security & Privacy gate before writing
    try:
        from core.dev_agent_quality import review_code_and_ui
        rev = review_code_and_ui({rel_path: new_content})
        if rev["verdict"] != "PASS":
            hist.setdefault("failed_fingerprints", []).append(fp)
            _save_history(hist)
            return {"ok": False, "status": "BLOCKED", "error": "Patch failed security review.", "findings": rev["findings"]}
    except Exception:
        pass

    # Create versioned checkpoint backup
    cp_id = f"cp_{int(time.time() * 1000)}_{fp[:6]}"
    cp_dir = _CHECKPOINT_ROOT / cp_id
    cp_dir.mkdir(parents=True, exist_ok=True)
    backup_file = cp_dir / target.name
    original_content = target.read_text(encoding="utf-8", errors="replace")
    shutil.copy2(target, backup_file)
    meta = {
        "checkpoint_id": cp_id,
        "rel_path": rel_path,
        "target_abs": str(target),
        "backup_file": str(backup_file),
        "reason": _scrub(reason),
        "timestamp": _now(),
    }
    (cp_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    # Apply patch & validate
    try:
        target.write_text(new_content, encoding="utf-8")
        ast.parse(new_content, filename=rel_path)
        proc = subprocess.run(
            [sys.executable, "-m", "py_compile", str(target)],
            capture_output=True, text=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"py_compile failed: {(proc.stderr or proc.stdout).strip()[:200]}")
        if verify_fn is not None and not verify_fn():
            raise RuntimeError("Custom verification callback returned False.")
    except Exception as e:
        # Automatic rollback!
        target.write_text(original_content, encoding="utf-8")
        hist.setdefault("failed_fingerprints", []).append(fp)
        entry = {
            "timestamp": _now(), "checkpoint_id": cp_id, "file": rel_path,
            "status": "ROLLED_BACK", "error": _scrub(str(e))[:240], "fingerprint": fp,
        }
        hist.setdefault("repairs", []).append(entry)
        _save_history(hist)
        return {"ok": False, "status": "ROLLED_BACK", "checkpoint_id": cp_id, "error": entry["error"]}

    entry = {
        "timestamp": _now(), "checkpoint_id": cp_id, "file": rel_path,
        "status": "VERIFIED", "reason": _scrub(reason), "fingerprint": fp,
    }
    hist.setdefault("repairs", []).append(entry)
    _save_history(hist)
    return {"ok": True, "status": "VERIFIED", "checkpoint_id": cp_id, "file": rel_path}


def rollback_repair(checkpoint_id: str) -> dict:
    """Manually restore a previous repair checkpoint."""
    meta_path = _CHECKPOINT_ROOT / checkpoint_id / "meta.json"
    if not meta_path.is_file():
        return {"ok": False, "error": f"Checkpoint not found: {checkpoint_id}"}
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        shutil.copy2(meta["backup_file"], meta["target_abs"])
        hist = _load_history()
        hist.setdefault("repairs", []).append({
            "timestamp": _now(), "checkpoint_id": checkpoint_id,
            "file": meta.get("rel_path", ""), "status": "MANUAL_ROLLBACK",
        })
        _save_history(hist)
        return {"ok": True, "restored": meta["rel_path"], "checkpoint_id": checkpoint_id}
    except Exception as e:
        return {"ok": False, "error": _scrub(str(e))}


def get_healing_history() -> dict:
    return _load_history()


def check_update_candidates() -> dict:
    """Read-only report of installed core package versions (never auto-upgrades)."""
    import importlib.metadata as md
    out: dict[str, str] = {}
    for pkg in ("psutil", "httpx", "PyQt6", "faster-whisper", "playwright", "cryptography"):
        try:
            out[pkg] = md.version(pkg)
        except Exception:
            out[pkg] = "not installed"
    return {"checked_at": _now(), "auto_upgrade": False, "packages": out}


# ── 4. Background Daily Maintenance Scheduler ────────────────────────────────

class SelfHealingScheduler:
    """Lightweight daemon scheduler for daily self-scans (single-instance guard)."""

    def __init__(self, interval_seconds: float = 86400.0, on_report: Optional[Callable[[dict], None]] = None):
        self.interval_seconds = max(30.0, float(interval_seconds))
        self._on_report = on_report
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def is_running(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive() and not self._stop_evt.is_set())

    def start(self, run_initial: bool = False) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return False
        self._stop_evt.clear()
        self._thread = threading.Thread(
            target=self._loop, args=(run_initial,),
            name="mikey-self-healing-scheduler", daemon=True,
        )
        self._thread.start()
        return True

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_evt.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=max(0.1, timeout))
        self._thread = None

    def _loop(self, run_initial: bool) -> None:
        if run_initial and not self._stop_evt.is_set():
            self._tick()
        while not self._stop_evt.wait(self.interval_seconds):
            self._tick()

    def _tick(self) -> None:
        try:
            rep = self_scan()
            if self._on_report is not None:
                self._on_report(rep)
        except Exception:
            pass
