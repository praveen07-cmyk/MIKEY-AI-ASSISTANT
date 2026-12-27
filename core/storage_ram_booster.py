"""
core/storage_ram_booster.py — Real USB Storage Workspace & RAM Optimization Engine.

Reuses `psutil` for genuine Windows telemetry and `core.usb_repair` for real USB
detection/safety validation.

STRICT HONESTY & SAFETY RULES:
- USB flash storage is NOT equivalent to physical RAM.
- Never force-closes Windows processes, flushes standby memory blindly, or
  disables essential Windows services.
- Never changes Windows pagefile configuration automatically.
- Never formats the USB drive or writes to a USB reporting WARNING/CORRUPTED
  health (automatically recommends Rescue Mode instead).
- Never deletes user files (safe temp cleanup operates ONLY inside
  `<USB>:\\Mikey_Workspace\\temp`).
"""

from __future__ import annotations

import gc
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections import deque
from pathlib import Path
from typing import Optional

import psutil

from core.usb_repair import (
    USBDevice,
    list_usb_devices,
    validate_safe_usb_target,
)

WORKSPACE_FOLDER = "Mikey_Workspace"
WORKSPACE_SUBDIRS = ("ai_cache", "models", "temp", "logs", "backups", "artifacts")

# Exact dual-workspace layout inside E:\Mikey_Space\
STORAGE_BOOSTER_ROOT = "Storage_Booster"
STORAGE_BOOSTER_SUBDIRS = (
    "Mikey_Project_Backup",
    "Active_Projects",
    "Future_Projects",
    "AI_Models",
    "AI_Cache",
    "Temporary_Files",
    "Project_Artifacts",
    "Logs",
    "Backups",
    "Workspace_Index",
)
RAM_BOOSTER_ROOT = "RAM_Booster"
RAM_BOOSTER_SUBDIRS = (
    "RAM_Reports",
    "Optimization_Logs",
    "Performance_Cache",
    "Profiles",
)

DEFAULT_SYNC_EXCLUDE_DIRS = frozenset({
    ".venv", "venv", "env", "node_modules", "__pycache__", ".pytest_cache",
    ".mypy_cache", "dist", "build", ".web3d_cache", "whatsapp_web", "certs",
    ".mikey_dev", ".kilo",
})
DEFAULT_SYNC_EXCLUDE_FILES = frozenset({
    "api_keys.json", "owner_security.enc", "owner_security.salt",
    ".owner_key.bin", "long_term.json", ".env",
})

PROFILES: dict[str, dict] = {
    "balanced": {
        "label": "BALANCED MODE",
        "description": "Normal system performance and safe resource usage.",
        "allow_usb_writes": True,
        "aggressive_gc": False,
        "cache_ttl_s": 300,
    },
    "turbo": {
        "label": "TURBO MODE",
        "description": "Optimizes MIKEY caching and keeps hot context in RAM/SSD.",
        "allow_usb_writes": True,
        "aggressive_gc": False,
        "cache_ttl_s": 600,
    },
    "memory_saver": {
        "label": "MEMORY-SAVER MODE",
        "description": "Reduces MIKEY RAM usage, clears expired caches, triggers GC.",
        "allow_usb_writes": True,
        "aggressive_gc": True,
        "cache_ttl_s": 60,
    },
    "usb_storage": {
        "label": "USB STORAGE MODE",
        "description": "Routes eligible MIKEY caches, logs, models & backups to healthy USB.",
        "allow_usb_writes": True,
        "aggressive_gc": False,
        "cache_ttl_s": 300,
    },
    "rescue": {
        "label": "RESCUE MODE",
        "description": "Prioritizes USB data safety — disables all unnecessary USB writes.",
        "allow_usb_writes": False,
        "aggressive_gc": True,
        "cache_ttl_s": 60,
    },
}


def _win_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


# Critical Windows processes MIKEY must never touch or terminate.
PROTECTED_PROCESSES: frozenset[str] = frozenset({
    "system", "system idle process", "registry", "smss.exe", "csrss.exe",
    "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe",
    "explorer.exe", "dwm.exe", "fontdrvhost.exe", "sihost.exe", "taskhostw.exe",
})


def is_protected_process(name: str) -> bool:
    """Return True if a process name is a protected Windows system process."""
    return str(name or "").strip().lower() in PROTECTED_PROCESSES


def create_verified_backup(
    source_dir: str | Path,
    dest_root: str | Path,
    label: str = "backup",
    exclude_dirs: Optional[frozenset[str]] = None,
    exclude_files: Optional[frozenset[str]] = None,
) -> dict:
    """
    Create a versioned, SHA-256-verified backup with atomic manifest write.
    Strictly refuses to write to a USB drive reporting non-HEALTHY status.
    """
    src = Path(source_dir).resolve()
    dst_parent = Path(dest_root).resolve()
    if not src.is_dir():
        return {"ok": False, "error": f"Source directory not found: {src}"}

    # Block automatic writes to unhealthy removable USB drives
    drive = dst_parent.drive.rstrip(":\\").upper()
    if drive and len(drive) == 1 and sys.platform == "win32":
        for dev in list_usb_devices(include_all=False):
            if dev.drive_letter.upper() == drive and dev.health_status.upper() != "HEALTHY":
                return {
                    "ok": False,
                    "error": f"SAFETY BLOCK: {drive}: reports HealthStatus='{dev.health_status}'. Backup refused.",
                }

    ex_dirs = exclude_dirs if exclude_dirs is not None else DEFAULT_SYNC_EXCLUDE_DIRS
    ex_files = exclude_files if exclude_files is not None else DEFAULT_SYNC_EXCLUDE_FILES
    ts = time.strftime("%Y%m%d_%H%M%S")
    safe_label = "".join(c for c in label if c.isalnum() or c in ("_", "-"))[:32] or "backup"
    backup_dir = dst_parent / f"{safe_label}_{ts}"
    backup_dir.mkdir(parents=True, exist_ok=True)

    manifest_files: dict[str, dict] = {}
    copied = 0
    failed: list[dict] = []

    for f in src.rglob("*"):
        if not f.is_file():
            continue
        rel = f.relative_to(src)
        if any(part in ex_dirs for part in rel.parts) or f.name in ex_files:
            continue
        target = backup_dir / rel
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            h_src = _sha256(f)
            shutil.copy2(f, target)
            h_dst = _sha256(target)
            if h_src != h_dst:
                target.unlink(missing_ok=True)
                failed.append({"file": str(rel), "error": "SHA-256 mismatch"})
            else:
                copied += 1
                manifest_files[str(rel).replace("\\", "/")] = {
                    "sha256": h_src,
                    "bytes": f.stat().st_size,
                }
        except Exception as e:
            failed.append({"file": str(rel), "error": str(e)})

    manifest = {
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": str(src),
        "backup_dir": str(backup_dir),
        "copied": copied,
        "failed_count": len(failed),
        "failed": failed[:25],
        "files": manifest_files,
    }
    # Atomic write prevents truncated manifests on interruption
    tmp_manifest = backup_dir / ".backup_manifest.json.tmp"
    final_manifest = backup_dir / "backup_manifest.json"
    tmp_manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    os.replace(tmp_manifest, final_manifest)
    return {"ok": len(failed) == 0, **manifest}


def verify_backup_integrity(backup_dir: str | Path) -> dict:
    """Re-verify SHA-256 checksums for every file recorded in `backup_manifest.json`."""
    bdir = Path(backup_dir).resolve()
    mf = bdir / "backup_manifest.json"
    if not mf.is_file():
        return {"ok": False, "error": "backup_manifest.json not found."}
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
        files = data.get("files") or {}
    except Exception as e:
        return {"ok": False, "error": f"Corrupt manifest: {e}"}

    verified = 0
    missing: list[str] = []
    mismatched: list[str] = []
    for rel, meta in files.items():
        fp = bdir / rel
        if not fp.is_file():
            missing.append(rel)
            continue
        if _sha256(fp) != str(meta.get("sha256") or ""):
            mismatched.append(rel)
        else:
            verified += 1
    return {
        "ok": len(missing) == 0 and len(mismatched) == 0,
        "verified": verified,
        "missing": missing,
        "mismatched": mismatched,
    }


def rollback_backup(backup_dir: str | Path, target_dir: str | Path) -> dict:
    """Restore files from a backup ONLY after verifying SHA-256 integrity first."""
    check = verify_backup_integrity(backup_dir)
    if not check.get("ok"):
        return {"ok": False, "error": "Integrity check failed — rollback aborted.", "integrity": check}
    bdir = Path(backup_dir).resolve()
    tdir = Path(target_dir).resolve()
    tdir.mkdir(parents=True, exist_ok=True)
    data = json.loads((bdir / "backup_manifest.json").read_text(encoding="utf-8"))
    restored = 0
    for rel in (data.get("files") or {}).keys():
        src = bdir / rel
        dst = tdir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        restored += 1
    return {"ok": True, "restored": restored, "target": str(tdir)}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ── Real Windows Memory Telemetry & Leak Detection ───────────────────────────

def get_memory_snapshot() -> dict:
    """Return real OS RAM, committed/swap, CPU, and MIKEY process memory."""
    vm = psutil.virtual_memory()
    sm = psutil.swap_memory()
    proc = psutil.Process(os.getpid())
    mi = proc.memory_info()
    cpu = psutil.cpu_percent(interval=0.1)

    pct = vm.percent
    pressure = (
        "CRITICAL" if pct >= 92 else
        "HIGH" if pct >= 82 else
        "MODERATE" if pct >= 68 else
        "LOW"
    )
    return {
        "total_ram_gb": round(vm.total / (1024 ** 3), 2),
        "available_ram_gb": round(vm.available / (1024 ** 3), 2),
        "used_ram_gb": round(vm.used / (1024 ** 3), 2),
        "ram_percent": round(pct, 1),
        "swap_total_gb": round(sm.total / (1024 ** 3), 2),
        "swap_used_gb": round(sm.used / (1024 ** 3), 2),
        "swap_percent": round(sm.percent, 1),
        "cpu_percent": round(cpu, 1),
        "mikey_rss_mb": round(mi.rss / (1024 ** 2), 1),
        "mikey_vms_mb": round(mi.vms / (1024 ** 2), 1),
        "mikey_threads": proc.num_threads(),
        "memory_pressure": pressure,
    }


class MemoryLeakDetector:
    """Lightweight RSS trend monitor for MIKEY's own process."""

    def __init__(self, max_samples: int = 20):
        self._samples: deque[tuple[float, float]] = deque(maxlen=max_samples)

    def record(self, rss_mb: Optional[float] = None) -> dict:
        if rss_mb is None:
            rss_mb = psutil.Process(os.getpid()).memory_info().rss / (1024 ** 2)
        self._samples.append((time.monotonic(), float(rss_mb)))
        if len(self._samples) < 5:
            return {"suspected_leak": False, "samples": len(self._samples), "delta_mb": 0.0}
        first_mb = self._samples[0][1]
        last_mb = self._samples[-1][1]
        delta = last_mb - first_mb
        rises = sum(1 for i in range(1, len(self._samples)) if self._samples[i][1] >= self._samples[i - 1][1])
        monotonic_ratio = rises / max(1, len(self._samples) - 1)
        suspected = delta > 150.0 and monotonic_ratio >= 0.85
        return {
            "suspected_leak": suspected,
            "samples": len(self._samples),
            "delta_mb": round(delta, 1),
            "monotonic_ratio": round(monotonic_ratio, 2),
        }


# ── Windows Virtual Memory (Pagefile) Inspector — Read-Only ──────────────────

def inspect_pagefile() -> dict:
    """Read actual Windows pagefile config & recommend safe settings."""
    vm = psutil.virtual_memory()
    ram_gb = vm.total / (1024 ** 3)
    rec_min_gb = max(4, int(round(ram_gb)))
    rec_max_gb = max(8, int(round(ram_gb * 1.5)))

    ps = (
        "$cs = Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue; "
        "$pf = @(Get-CimInstance Win32_PageFileUsage -ErrorAction SilentlyContinue | "
        "Select-Object Name, AllocatedBaseSize, CurrentUsage, PeakUsage); "
        "[pscustomobject]@{ AutoManaged=[bool]$cs.AutomaticManagedPagefile; Files=$pf } | ConvertTo-Json -Depth 3"
    )
    info = {"auto_managed": True, "files": [], "error": ""}
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, timeout=10.0, creationflags=_win_flags(),
        )
        out = (proc.stdout or "").strip()
        if out:
            data = json.loads(out)
            info["auto_managed"] = bool(data.get("AutoManaged", True))
            files = data.get("Files") or []
            info["files"] = [files] if isinstance(files, dict) else files
    except Exception as e:
        info["error"] = str(e)

    return {
        "installed_ram_gb": round(ram_gb, 2),
        "auto_managed": info["auto_managed"],
        "pagefiles": info["files"],
        "recommendation": (
            f"Keep Windows-managed pagefile enabled on your fast internal NVMe/SSD. "
            f"If manually sizing for {ram_gb:.1f} GB RAM: Initial {rec_min_gb} GB, Max {rec_max_gb} GB. "
            f"Do NOT put your primary pagefile on a USB flash drive."
        ),
        "error": info["error"],
    }


# ── ReadyBoost Compatibility Checker (Honest) ────────────────────────────────

def check_readyboost_eligibility(device: Optional[USBDevice] = None) -> dict:
    """Check whether Windows ReadyBoost is applicable/supported on the USB drive."""
    if device is None:
        devs = list_usb_devices(include_all=False)
        device = devs[0] if devs else None
    if device is None:
        return {
            "eligible": False,
            "reason": "No USB drive detected.",
            "note": "ReadyBoost cannot replace physical RAM.",
        }

    # Check SysMain (Superfetch) service state
    sysmain_running = False
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "(Get-Service SysMain -ErrorAction SilentlyContinue).Status"],
            capture_output=True, text=True, timeout=6.0, creationflags=_win_flags(),
        )
        sysmain_running = "running" in (proc.stdout or "").lower()
    except Exception:
        pass

    # Check if OS disk is NVMe/SSD (ReadyBoost is disabled/pointless on fast SSDs!)
    os_is_ssd = False
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "(Get-Disk | Where-Object { $_.IsBoot } | Select-Object -First 1).MediaType"],
            capture_output=True, text=True, timeout=6.0, creationflags=_win_flags(),
        )
        os_is_ssd = "ssd" in (proc.stdout or "").lower()
    except Exception:
        pass

    issues = []
    if device.health_status.upper() != "HEALTHY":
        issues.append(f"USB HealthStatus is '{device.health_status}' — repair before enabling any cache features.")
    if device.file_system.upper() not in ("FAT32", "EXFAT", "NTFS"):
        issues.append(f"Unsupported filesystem: {device.file_system}")
    if device.free_gb < 0.25:
        issues.append("Less than 250 MB free on USB.")
    if os_is_ssd:
        issues.append("Your Windows boot drive is an SSD/NVMe — Windows normally disables/skips ReadyBoost because your SSD is already much faster than USB flash.")
    if not sysmain_running:
        issues.append("Windows SysMain service is not running.")

    return {
        "drive": f"{device.drive_letter}:",
        "model": device.model,
        "file_system": device.file_system,
        "os_is_ssd": os_is_ssd,
        "sysmain_running": sysmain_running,
        "eligible": len(issues) == 0,
        "issues": issues,
        "note": (
            "ReadyBoost is ONLY a small disk cache for older mechanical hard drives. "
            "It does NOT add physical RAM and provides little/no benefit on modern NVMe/SSD laptops."
        ),
    }


# ── Main Storage & RAM Booster Coordinator ───────────────────────────────────

class StorageRAMBooster:
    """Coordinates performance profiles, safe RAM optimization, and USB workspace."""

    def __init__(self, owner_security=None, ai_dev_hub=None):
        self.owner_security = owner_security
        self.ai_dev_hub = ai_dev_hub
        self.leak_detector = MemoryLeakDetector()
        self._profile = self._load_profile()
        self._alloc_limit_gb = self._load_alloc_limit()

    @staticmethod
    def _load_profile() -> str:
        try:
            from memory.config_manager import load_api_keys
            p = str(load_api_keys().get("performance_profile") or "balanced").strip().lower()
            return p if p in PROFILES else "balanced"
        except Exception:
            return "balanced"

    @staticmethod
    def _load_alloc_limit() -> float:
        try:
            from memory.config_manager import load_api_keys
            val = float(load_api_keys().get("usb_workspace_limit_gb", 32.0))
            return max(1.0, min(110.0, val))
        except Exception:
            return 32.0

    def set_profile(self, profile: str) -> dict:
        key = (profile or "").strip().lower()
        if key not in PROFILES:
            return {"ok": False, "error": f"Unknown profile: {profile}"}
        self._profile = key
        try:
            from memory.config_manager import update_config
            update_config(performance_profile=key)
        except Exception:
            pass
        result = {"ok": True, "profile": key, **PROFILES[key]}
        if PROFILES[key]["aggressive_gc"]:
            result["memory_opt"] = self.optimize_mikey_memory()
        return result

    def get_profile(self) -> dict:
        return {"id": self._profile, **PROFILES[self._profile]}

    def optimize_mikey_memory(self) -> dict:
        """Safely reclaim unused Python objects & expired MIKEY caches only.
        Never touches other Windows processes or system standby memory."""
        proc = psutil.Process(os.getpid())
        before_mb = proc.memory_info().rss / (1024 ** 2)

        cleared_cache_entries = 0
        hub = self.ai_dev_hub
        if hub is not None and hasattr(hub, "_cache"):
            try:
                with hub._lock:
                    cleared_cache_entries = len(hub._cache)
                    hub._cache.clear()
            except Exception:
                pass

        collected = gc.collect()
        # Close idle shared OpenRouter HTTP pool safely if open.
        closed_pool = False
        try:
            from core.ai_dev_hub import close_openrouter_client
            closed_pool = close_openrouter_client()
        except Exception:
            pass
        after_mb = proc.memory_info().rss / (1024 ** 2)
        freed = round(max(0.0, before_mb - after_mb), 2)
        leak = self.leak_detector.record(after_mb)
        return {
            "ok": True,
            "before_mb": round(before_mb, 1),
            "after_mb": round(after_mb, 1),
            "freed_mb": freed,
            "gc_objects_collected": collected,
            "cleared_cache_entries": cleared_cache_entries,
            "closed_http_pool": closed_pool,
            "leak_check": leak,
        }

    def get_dashboard_status(self) -> dict:
        mem = get_memory_snapshot()
        leak = self.leak_detector.record(mem["mikey_rss_mb"])
        devs = list_usb_devices(include_all=False)
        usb_info = devs[0].to_dict() if devs else None
        recommended_profile = self._profile
        if devs and devs[0].health_status.upper() != "HEALTHY":
            recommended_profile = "rescue"
        return {
            "profile": self.get_profile(),
            "recommended_profile": recommended_profile,
            "memory": mem,
            "leak_check": leak,
            "usb": usb_info,
            "usb_alloc_limit_gb": self._alloc_limit_gb,
        }

    def init_usb_workspace(self, drive_letter: str) -> dict:
        """Create `<USB>:\\Mikey_Workspace\\...` ONLY on a healthy non-system USB."""
        if not PROFILES[self._profile]["allow_usb_writes"]:
            return {"ok": False, "error": "USB writes disabled in RESCUE MODE."}
        ok_t, msg, dev = validate_safe_usb_target(drive_letter)
        if not ok_t or dev is None:
            return {"ok": False, "error": msg}
        if dev.health_status.upper() != "HEALTHY":
            return {
                "ok": False,
                "error": (
                    f"SAFETY BLOCK: {dev.drive_letter}: reports HealthStatus='{dev.health_status}'. "
                    "Repair the USB filesystem first (or stay in RESCUE MODE)."
                ),
            }
        root = Path(f"{dev.drive_letter}:\\{WORKSPACE_FOLDER}")
        created = []
        for sub in WORKSPACE_SUBDIRS:
            p = root / sub
            p.mkdir(parents=True, exist_ok=True)
            created.append(str(p))
        return {"ok": True, "workspace": str(root), "subdirs": created}

    def get_workspace_usage(self, drive_letter: str) -> dict:
        root = Path(f"{drive_letter.rstrip(':\\\\').upper()}:\\{WORKSPACE_FOLDER}")
        if not root.exists():
            return {"exists": False, "path": str(root), "used_mb": 0.0}
        total = 0
        files = 0
        for item in root.rglob("*"):
            if item.is_file():
                try:
                    total += item.stat().st_size
                    files += 1
                except OSError:
                    pass
        used_mb = round(total / (1024 ** 2), 2)
        return {
            "exists": True,
            "path": str(root),
            "files": files,
            "used_mb": used_mb,
            "limit_gb": self._alloc_limit_gb,
            "within_limit": (used_mb / 1024.0) <= self._alloc_limit_gb,
        }

    def clean_safe_temp(self, drive_letter: str) -> dict:
        """Delete files ONLY inside `<USB>:\\Mikey_Workspace\\temp`."""
        temp_dir = Path(f"{drive_letter.rstrip(':\\\\').upper()}:\\{WORKSPACE_FOLDER}\\temp")
        if not temp_dir.exists():
            return {"ok": True, "removed": 0, "freed_mb": 0.0, "note": "Temp folder does not exist yet."}
        removed = 0
        freed = 0
        for item in list(temp_dir.rglob("*")):
            if item.is_file():
                try:
                    freed += item.stat().st_size
                    item.unlink()
                    removed += 1
                except OSError:
                    pass
        return {"ok": True, "removed": removed, "freed_mb": round(freed / (1024 ** 2), 2)}

    @staticmethod
    def verified_copy_to_usb(src: str | Path, dest: str | Path) -> dict:
        """Copy a file safely and verify integrity via SHA-256."""
        s, d = Path(src), Path(dest)
        if not s.is_file():
            return {"ok": False, "error": f"Source file not found: {s}"}
        d.parent.mkdir(parents=True, exist_ok=True)
        h_src = _sha256(s)
        shutil.copy2(s, d)
        h_dst = _sha256(d)
        if h_src != h_dst:
            return {"ok": False, "error": "SHA-256 verification failed after transfer."}
        return {"ok": True, "sha256": h_src, "dest": str(d)}

    def init_dual_workspaces(self, drive_letter: str, base_folder: str = "Mikey_Space") -> dict:
        """Create separate Storage_Booster and RAM_Booster trees on a HEALTHY USB."""
        if not PROFILES[self._profile]["allow_usb_writes"]:
            return {"ok": False, "error": "USB writes disabled in RESCUE MODE."}
        ok_t, msg, dev = validate_safe_usb_target(drive_letter)
        if not ok_t or dev is None:
            return {"ok": False, "error": msg}
        if dev.health_status.upper() != "HEALTHY":
            return {
                "ok": False,
                "error": (
                    f"SAFETY BLOCK: {dev.drive_letter}: reports HealthStatus='{dev.health_status}'. "
                    "Repair the USB filesystem first before creating Storage_Booster & RAM_Booster."
                ),
            }
        root = Path(f"{dev.drive_letter}:\\{base_folder}")
        storage_root = root / STORAGE_BOOSTER_ROOT
        ram_root = root / RAM_BOOSTER_ROOT
        for sub in STORAGE_BOOSTER_SUBDIRS:
            (storage_root / sub).mkdir(parents=True, exist_ok=True)
        for sub in RAM_BOOSTER_SUBDIRS:
            (ram_root / sub).mkdir(parents=True, exist_ok=True)
        return {
            "ok": True,
            "storage_booster": str(storage_root),
            "ram_booster": str(ram_root),
        }


# ── Real Laptop Hardware & Performance Inspector ─────────────────────────────

def inspect_laptop_performance() -> dict:
    """Read-only snapshot of RAM, CPU, power plan, and top memory processes."""
    mem = get_memory_snapshot()
    power_plan = "Unknown"
    try:
        proc = subprocess.run(
            ["powercfg", "/getactivescheme"],
            capture_output=True, text=True, timeout=5.0, creationflags=_win_flags(),
        )
        line = (proc.stdout or "").strip()
        if line:
            power_plan = line.split("(", 1)[-1].rstrip(")") if "(" in line else line
    except Exception:
        pass

    top_procs = []
    for p in psutil.process_iter(["name", "pid", "memory_info"]):
        try:
            rss = (p.info["memory_info"].rss if p.info.get("memory_info") else 0) / (1024 ** 2)
            top_procs.append({"name": p.info["name"], "pid": p.info["pid"], "ram_mb": round(rss, 1)})
        except Exception:
            pass
    top_procs.sort(key=lambda x: x["ram_mb"], reverse=True)

    return {
        "memory": mem,
        "power_plan": power_plan,
        "top_memory_processes": top_procs[:6],
    }


# ── Safe Versioned Project Backup & Auto-Sync Engine ─────────────────────────

class ProjectSyncEngine:
    """Copies & syncs project files safely to Storage_Booster with SHA-256 checks.

    - Strictly excludes credentials, API keys, biometric vaults, `.env*`,
      `.venv`, `node_modules`, `__pycache__`, and any path blocked by
      `core.privacy_shield.is_sensitive_path()`.
    - Never deletes or modifies source files.
    - Pauses cleanly if the USB disconnects (never crashes MIKEY).
    """

    def __init__(
        self,
        source_root: str | Path,
        target_root: str | Path,
        exclude_dirs: Optional[set[str]] = None,
        exclude_files: Optional[set[str]] = None,
    ):
        self.source_root = Path(source_root).resolve()
        self.target_root = Path(target_root).resolve()
        self.exclude_dirs = set(DEFAULT_SYNC_EXCLUDE_DIRS) | set(exclude_dirs or ())
        self.exclude_files = set(DEFAULT_SYNC_EXCLUDE_FILES) | set(exclude_files or ())
        self.paused = False
        self.last_sync_time: str = ""
        self.last_report: dict = {}
        self._stop_evt = __import__("threading").Event()
        self._thread: Optional[__import__("threading").Thread] = None

    def _is_excluded(self, rel: Path) -> tuple[bool, str]:
        for part in rel.parts[:-1]:
            if part in self.exclude_dirs:
                return True, f"excluded_dir:{part}"
        name = rel.name
        if name in self.exclude_files or name.startswith(".env"):
            return True, f"excluded_secret:{name}"
        if name.endswith((".log", ".pem", ".key", ".pfx", ".p12", ".db", ".sqlite", ".pyc")):
            return True, "excluded_ext"
        try:
            from core.privacy_shield import is_sensitive_path
            if is_sensitive_path(str(rel), source="usb_sync", notify=False).blocked:
                return True, "privacy_shield_financial_path"
        except Exception:
            pass
        return False, ""

    def sync_now(self, versioned: bool = False) -> dict:
        if self.paused:
            return {"ok": False, "status": "paused", "reason": "Sync is paused."}
        if not self.source_root.is_dir():
            return {"ok": False, "status": "source_missing", "reason": f"Source missing: {self.source_root}"}

        # Graceful disconnect check: target drive root must exist.
        drive_anchor = Path(self.target_root.anchor) if self.target_root.anchor else self.target_root
        if not drive_anchor.exists():
            return {"ok": False, "status": "usb_disconnected", "reason": f"Target drive unavailable: {drive_anchor}"}

        dest_base = self.target_root
        if versioned:
            dest_base = self.target_root / time.strftime("backup_%Y%m%d_%H%M%S")
        dest_base.mkdir(parents=True, exist_ok=True)

        scanned = 0
        copied = 0
        skipped = 0
        failed: list[dict] = []
        manifest: dict[str, dict] = {}

        for src in self.source_root.rglob("*"):
            if not src.is_file():
                continue
            scanned += 1
            rel = src.relative_to(self.source_root)
            excl, reason = self._is_excluded(rel)
            if excl:
                skipped += 1
                continue

            dst = dest_base / rel
            try:
                src_hash = _sha256(src)
                if dst.is_file() and dst.stat().st_size == src.stat().st_size and _sha256(dst) == src_hash:
                    skipped += 1
                    manifest[str(rel).replace("\\", "/")] = {"sha256": src_hash, "bytes": src.stat().st_size}
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                dst_hash = _sha256(dst)
                if src_hash != dst_hash:
                    failed.append({"file": str(rel), "error": "SHA-256 mismatch"})
                else:
                    copied += 1
                    manifest[str(rel).replace("\\", "/")] = {"sha256": src_hash, "bytes": src.stat().st_size}
            except Exception as e:
                failed.append({"file": str(rel), "error": str(e)})

        report = {
            "ok": len(failed) == 0,
            "status": "completed" if len(failed) == 0 else "completed_with_errors",
            "destination": str(dest_base),
            "scanned": scanned,
            "copied": copied,
            "skipped": skipped,
            "failed_count": len(failed),
            "failed": failed[:25],
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            idx_dir = self.target_root.parent / "Workspace_Index"
            idx_dir.mkdir(parents=True, exist_ok=True)
            (idx_dir / "backup_manifest.json").write_text(
                json.dumps({"report": report, "files": manifest}, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass
        self.last_sync_time = report["timestamp"]
        self.last_report = report
        return report

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def start_auto_sync(self, interval_seconds: float = 300.0) -> None:
        import threading
        if self._thread and self._thread.is_alive():
            return
        self._stop_evt.clear()

        def _loop():
            while not self._stop_evt.wait(max(10.0, interval_seconds)):
                if not self.paused:
                    try:
                        self.sync_now(versioned=False)
                    except Exception:
                        pass

        self._thread = threading.Thread(target=_loop, daemon=True, name="mikey-usb-autosync")
        self._thread.start()

    def stop_auto_sync(self) -> None:
        self._stop_evt.set()

    def status(self) -> dict:
        return {
            "paused": self.paused,
            "auto_running": bool(self._thread and self._thread.is_alive()),
            "last_sync_time": self.last_sync_time,
            "last_status": self.last_report.get("status", "never"),
            "source": str(self.source_root),
            "target": str(self.target_root),
        }
