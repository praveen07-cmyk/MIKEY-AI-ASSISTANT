"""
core/usb_repair.py — Real Windows USB/Pendrive Master Repair & Recovery Engine.

Uses genuine Windows-native utilities (PowerShell Storage cmdlets, PnP device
inspection, Windows Event Log, and CHKDSK) with strict safety guardrails:
- Never formats a USB drive automatically.
- Never runs destructive DiskPart commands (clean/convert/delete partition).
- Never touches system/boot drives or silently modifies another drive.
- Never recovers files back onto the damaged source USB.
- Never overwrites existing destination files during recovery.
- Validates every drive letter and subprocess argument (no shell=True).
- Gates write/repair/recovery actions behind `core.owner_security`.
- Explains findings in both simple English and Tanglish.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

_DRIVE_RE = re.compile(r"^[A-Za-z]$")

STATUS_HEALTHY = "HEALTHY"
STATUS_WARNING = "WARNING"
STATUS_CORRUPTED = "CORRUPTED"
STATUS_RECOVERY_REQUIRED = "RECOVERY REQUIRED"
STATUS_REPAIRING = "REPAIRING"
STATUS_REPAIRED = "REPAIRED"
STATUS_HARDWARE_FAILURE = "HARDWARE FAILURE SUSPECTED"


def _win_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _normalize_letter(letter: str) -> str:
    clean = (letter or "").strip().rstrip(":\\/")
    if not _DRIVE_RE.match(clean):
        raise ValueError(f"Invalid drive letter: {letter!r}")
    return clean.upper()


def _run_ps_json(script: str, timeout: float = 15.0) -> tuple[bool, object, str]:
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=timeout, creationflags=_win_flags(),
        )
        out = (proc.stdout or "").strip()
        if proc.returncode != 0 and not out:
            return False, None, (proc.stderr or "PowerShell error").strip()[:400]
        if not out:
            return True, [], ""
        return True, json.loads(out), ""
    except subprocess.TimeoutExpired:
        return False, None, "PowerShell command timed out."
    except ValueError as e:
        return False, None, f"Failed to parse PowerShell JSON: {e}"
    except Exception as e:
        return False, None, str(e)


@dataclass
class USBDevice:
    drive_letter: str
    label: str
    model: str
    manufacturer: str
    serial_number: str
    disk_number: int
    bus_type: str
    partition_style: str
    file_system: str
    health_status: str
    operational_status: str
    is_read_only: bool
    is_system: bool
    is_boot: bool
    size_bytes: int
    free_bytes: int
    app_status: str = STATUS_HEALTHY
    notes: list[str] = field(default_factory=list)

    @property
    def size_gb(self) -> float:
        return round(self.size_bytes / (1024 ** 3), 2) if self.size_bytes else 0.0

    @property
    def free_gb(self) -> float:
        return round(self.free_bytes / (1024 ** 3), 2) if self.free_bytes else 0.0

    def to_dict(self) -> dict:
        return {
            "drive_letter": self.drive_letter,
            "label": self.label,
            "model": self.model,
            "manufacturer": self.manufacturer,
            "serial_number": self.serial_number,
            "disk_number": self.disk_number,
            "bus_type": self.bus_type,
            "partition_style": self.partition_style,
            "file_system": self.file_system,
            "health_status": self.health_status,
            "operational_status": self.operational_status,
            "is_read_only": self.is_read_only,
            "is_system": self.is_system,
            "is_boot": self.is_boot,
            "size_gb": self.size_gb,
            "free_gb": self.free_gb,
            "app_status": self.app_status,
            "notes": list(self.notes),
        }


def list_usb_devices(include_all: bool = False) -> list[USBDevice]:
    """Enumerate connected USB storage devices using Windows Storage cmdlets."""
    filter_expr = "" if include_all else "| Where-Object { $_.BusType -eq 'USB' }"
    ps = (
        f"$disks = @(Get-Disk {filter_expr}); "
        "$allParts = @(Get-Partition -ErrorAction SilentlyContinue); "
        "$allVols = @(Get-Volume -ErrorAction SilentlyContinue); "
        "$out = @(); "
        "foreach ($d in $disks) { "
        "  $parts = @($allParts | Where-Object { $_.DiskNumber -eq $d.Number }); "
        "  if ($parts.Count -eq 0) { "
        "    $out += [pscustomobject]@{ "
        "      DriveLetter=''; Label=''; Model=[string]$d.FriendlyName; Manufacturer=[string]$d.Manufacturer; "
        "      Serial=[string]$d.SerialNumber; DiskNumber=[int]$d.Number; BusType=[string]$d.BusType; "
        "      PartitionStyle=[string]$d.PartitionStyle; FileSystem='UNALLOCATED'; "
        "      HealthStatus=[string]$d.HealthStatus; OperationalStatus=[string]$d.OperationalStatus; "
        "      IsReadOnly=[bool]$d.IsReadOnly; IsSystem=[bool]$d.IsSystem; IsBoot=[bool]$d.IsBoot; "
        "      Size=[int64]$d.Size; Free=[int64]0 "
        "    }; continue "
        "  } "
        "  foreach ($p in $parts) { "
        "    $dl = if ($p.DriveLetter -and [string]$p.DriveLetter -ne '') { [string]$p.DriveLetter } else { '' }; "
        "    $v = if ($dl) { $allVols | Where-Object { [string]$_.DriveLetter -eq $dl } | Select-Object -First 1 } else { $null }; "
        "    $fs = if ($v -and $v.FileSystem) { [string]$v.FileSystem } else { 'RAW' }; "
        "    $lbl = if ($v -and $v.FileSystemLabel) { [string]$v.FileSystemLabel } else { '' }; "
        "    $hs = if ($v -and $v.HealthStatus) { [string]$v.HealthStatus } else { [string]$d.HealthStatus }; "
        "    $os = if ($v -and $v.OperationalStatus) { [string]$v.OperationalStatus } else { [string]$d.OperationalStatus }; "
        "    $sz = if ($v -and $v.Size) { [int64]$v.Size } else { [int64]$p.Size }; "
        "    $fr = if ($v -and $v.SizeRemaining) { [int64]$v.SizeRemaining } else { [int64]0 }; "
        "    if ($dl -eq '' -and $fs -eq 'RAW' -and $p.Type -eq 'Reserved') { continue } "
        "    $out += [pscustomobject]@{ "
        "      DriveLetter=$dl; Label=$lbl; Model=[string]$d.FriendlyName; Manufacturer=[string]$d.Manufacturer; "
        "      Serial=[string]$d.SerialNumber; DiskNumber=[int]$d.Number; BusType=[string]$d.BusType; "
        "      PartitionStyle=[string]$d.PartitionStyle; FileSystem=$fs; "
        "      HealthStatus=$hs; OperationalStatus=$os; "
        "      IsReadOnly=[bool]$d.IsReadOnly; IsSystem=[bool]$d.IsSystem; IsBoot=[bool]$d.IsBoot; "
        "      Size=$sz; Free=$fr "
        "    } "
        "  } "
        "}; "
        "$out | ConvertTo-Json -Depth 3"
    )
    ok, data, _ = _run_ps_json(ps, timeout=25.0)
    if not ok or data is None:
        return []
    rows = [data] if isinstance(data, dict) else (data if isinstance(data, list) else [])

    devices: list[USBDevice] = []
    for r in rows:
        dev = USBDevice(
            drive_letter=str(r.get("DriveLetter") or "").strip().upper(),
            label=str(r.get("Label") or "").strip(),
            model=str(r.get("Model") or "USB Storage Device").strip(),
            manufacturer=str(r.get("Manufacturer") or "").strip(),
            serial_number=str(r.get("Serial") or "").strip(),
            disk_number=int(r.get("DiskNumber") or -1),
            bus_type=str(r.get("BusType") or "").strip(),
            partition_style=str(r.get("PartitionStyle") or "").strip(),
            file_system=str(r.get("FileSystem") or "UNKNOWN").strip(),
            health_status=str(r.get("HealthStatus") or "Unknown").strip(),
            operational_status=str(r.get("OperationalStatus") or "Unknown").strip(),
            is_read_only=bool(r.get("IsReadOnly")),
            is_system=bool(r.get("IsSystem")),
            is_boot=bool(r.get("IsBoot")),
            size_bytes=int(r.get("Size") or 0),
            free_bytes=int(r.get("Free") or 0),
        )
        _classify_device(dev)
        devices.append(dev)
    return devices


def _classify_device(dev: USBDevice) -> None:
    fs_up = dev.file_system.upper()
    hs_up = dev.health_status.upper()
    if fs_up in ("RAW", "UNALLOCATED", "UNKNOWN") or not dev.drive_letter:
        dev.app_status = STATUS_RECOVERY_REQUIRED
        dev.notes.append("No healthy drive letter/filesystem detected (RAW or unallocated).")
    elif "UNHEALTHY" in hs_up or "FAIL" in dev.operational_status.upper():
        dev.app_status = STATUS_CORRUPTED
        dev.notes.append(f"Windows reports HealthStatus={dev.health_status}.")
    elif "WARNING" in hs_up:
        dev.app_status = STATUS_WARNING
        dev.notes.append("Windows reports filesystem WARNING — run read-only scan before writing.")
    else:
        dev.app_status = STATUS_HEALTHY
    if dev.is_read_only:
        dev.notes.append("Device is currently write-protected / read-only.")


def validate_safe_usb_target(drive_letter: str, devices: Optional[list[USBDevice]] = None) -> tuple[bool, str, Optional[USBDevice]]:
    """Verify target is an existing non-system, non-boot USB volume."""
    try:
        dl = _normalize_letter(drive_letter)
    except ValueError as e:
        return False, str(e), None
    if dl == "C":
        return False, "REFUSED: C:\\ is the Windows system drive.", None

    devs = devices if devices is not None else list_usb_devices(include_all=True)
    match = next((d for d in devs if d.drive_letter == dl), None)
    if match is None:
        return False, f"Drive {dl}: was not found.", None
    if match.is_system or match.is_boot:
        return False, f"REFUSED: {dl}: is marked as a System/Boot drive.", match
    if match.bus_type.upper() != "USB":
        return False, f"REFUSED: {dl}: has BusType='{match.bus_type}' (not a USB drive).", match
    return True, "OK", match


def detect_recovery_tools() -> dict:
    """Check whether trusted Windows recovery utilities are installed."""
    return {
        "chkdsk": bool(shutil.which("chkdsk")),
        "diskpart": bool(shutil.which("diskpart")),
        "winfr": bool(shutil.which("winfr")),
        "photorec": bool(shutil.which("photorec_win") or shutil.which("photorec")),
    }


def get_storage_event_logs(hours: int = 48, limit: int = 12) -> list[dict]:
    """Read recent Windows System Event Log entries related to USB/disk/filesystem."""
    ps = (
        f"$since = (Get-Date).AddHours(-{max(1, min(168, int(hours)))}); "
        "$ev = Get-WinEvent -FilterHashtable @{LogName='System'; StartTime=$since; Level=1,2,3} -ErrorAction SilentlyContinue "
        "| Where-Object { $_.ProviderName -match 'disk|Ntfs|exFAT|FAT|USBSTOR|volmgr|partmgr|VDS' } "
        f"| Select-Object -First {max(1, min(30, int(limit)))} TimeCreated, LevelDisplayName, ProviderName, Id, Message; "
        "$ev | ConvertTo-Json -Depth 2"
    )
    ok, data, _ = _run_ps_json(ps, timeout=12.0)
    if not ok or not data:
        return []
    rows = [data] if isinstance(data, dict) else data
    out = []
    for r in rows:
        out.append({
            "time": str(r.get("TimeCreated") or ""),
            "level": str(r.get("LevelDisplayName") or ""),
            "provider": str(r.get("ProviderName") or ""),
            "id": r.get("Id"),
            "message": str(r.get("Message") or "").strip()[:260],
        })
    return out


def get_usb_driver_diagnostics() -> list[dict]:
    """Check PnP status for USB storage controllers and disk drives."""
    ps = (
        "Get-PnpDevice -Class USB,DiskDrive -ErrorAction SilentlyContinue "
        "| Where-Object { $_.Status -ne 'OK' -or $_.FriendlyName -match 'USB|Mass Storage|Flash' } "
        "| Select-Object -First 25 Status, Class, FriendlyName, Problem "
        "| ConvertTo-Json -Depth 2"
    )
    ok, data, _ = _run_ps_json(ps, timeout=10.0)
    if not ok or not data:
        return []
    rows = [data] if isinstance(data, dict) else data
    return [{
        "status": str(r.get("Status") or ""),
        "class": str(r.get("Class") or ""),
        "name": str(r.get("FriendlyName") or ""),
        "problem": str(r.get("Problem") or ""),
    } for r in rows]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class RepairHistoryStore:
    """Persists non-sensitive repair logs in `memory/usb_repair_history.json`."""

    def __init__(self, path: Optional[Path] = None):
        if path is None:
            base = Path(__file__).resolve().parent.parent
            path = base / "memory" / "usb_repair_history.json"
        self.path = Path(path)

    def load(self) -> list[dict]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def append(self, entry: dict) -> None:
        items = self.load()
        items.append({"time": time.strftime("%Y-%m-%d %H:%M:%S"), **entry})
        items = items[-100:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(items, indent=2), encoding="utf-8")


class USBRepairEngine:
    """A-Z USB diagnostic, repair-planning, controlled repair, and safe recovery engine."""

    def __init__(self, owner_security=None, history_path: Optional[Path] = None):
        self.owner_security = owner_security
        self.history = RepairHistoryStore(history_path)

    def _check_owner_auth(self) -> Optional[str]:
        sec = self.owner_security
        if sec is not None and sec.is_locked():
            return "Access denied. Unlock MIKEY Owner Security before running USB repair or recovery actions."
        return None

    def scan_readonly(
        self,
        drive_letter: str,
        on_line: Optional[Callable[[str], None]] = None,
        timeout: float = 120.0,
    ) -> dict:
        """Run a genuine READ-ONLY `chkdsk <letter>:` scan (no /f, /r, or /x)."""
        ok_t, msg, dev = validate_safe_usb_target(drive_letter)
        if not ok_t or dev is None:
            return {"ok": False, "status": STATUS_WARNING, "error": msg}

        dl = dev.drive_letter
        lines: list[str] = []
        corruption_count = 0
        bad_sectors = False
        found_errors = False

        try:
            proc = subprocess.Popen(
                ["chkdsk", f"{dl}:"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, creationflags=_win_flags(),
            )
            start = time.monotonic()
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                if "Corruption was found" in line:
                    corruption_count += 1
                    found_errors = True
                if "found errors" in line.lower() or "found problems" in line.lower():
                    found_errors = True
                if "in bad sectors" in line.lower() and not line.lstrip().startswith("0 KB"):
                    bad_sectors = True
                if len(lines) < 400:
                    lines.append(line)
                    if on_line:
                        on_line(line)
                if time.monotonic() - start > timeout:
                    proc.kill()
                    lines.append("Scan stopped: timeout reached.")
                    break
            rc = proc.wait(timeout=5.0)
        except Exception as e:
            return {"ok": False, "status": STATUS_WARNING, "error": str(e)}

        if bad_sectors:
            status = STATUS_HARDWARE_FAILURE
            issue_type = "physical"
            en = f"Bad sectors detected on {dl}: — possible physical flash failure. Stop repeated repairs and back up accessible data immediately."
            ta = f"{dl}: drive-la bad sectors iruku — hardware failure chance iruku. Udane files-a safe drive-ku backup edunga."
        elif found_errors or corruption_count > 0:
            status = STATUS_CORRUPTED
            issue_type = "logical"
            en = f"Logical filesystem corruption detected on {dl}: ({corruption_count} corruption entries). Back up important data first, then repair with CHKDSK /f."
            ta = f"{dl}: drive-la filesystem corruption iruku ({corruption_count} entries). First backup eduthutu, appro CHKDSK /f repair pannalam."
        else:
            status = STATUS_HEALTHY
            issue_type = "none"
            en = f"No filesystem errors detected on {dl}:."
            ta = f"{dl}: drive healthy-aa iruku, endha filesystem error-um illa."

        self.history.append({
            "action": "scan_readonly",
            "drive": f"{dl}:",
            "model": dev.model,
            "status": status,
            "corruption_count": corruption_count,
            "bad_sectors": bad_sectors,
            "returncode": rc,
        })
        return {
            "ok": True,
            "drive": f"{dl}:",
            "device": dev.to_dict(),
            "status": status,
            "issue_type": issue_type,
            "found_errors": found_errors,
            "corruption_count": corruption_count,
            "bad_sectors": bad_sectors,
            "summary_en": en,
            "summary_ta": ta,
            "output_sample": "\n".join(lines[-80:]),
            "returncode": rc,
        }

    def build_repair_plan(self, scan_result: dict) -> dict:
        """Build a safe, risk-annotated repair plan from a diagnostic result."""
        status = scan_result.get("status", STATUS_WARNING)
        drive = scan_result.get("drive", "")
        if status == STATUS_HEALTHY:
            return {
                "status": status,
                "risk": "none",
                "steps": ["No repair needed. Use Safely Remove Hardware before unplugging."],
                "requires_approval": False,
            }
        if status == STATUS_HARDWARE_FAILURE:
            return {
                "status": status,
                "risk": "HIGH — physical failure suspected",
                "steps": [
                    f"STOP running repeated repair commands on {drive}.",
                    "Immediately recover accessible files to a separate healthy drive.",
                    "Consider sector-level imaging or professional data recovery if data is critical.",
                ],
                "requires_approval": True,
            }
        if status == STATUS_RECOVERY_REQUIRED:
            tools = detect_recovery_tools()
            rec_tool = "Windows File Recovery (winfr)" if tools["winfr"] else ("PhotoRec" if tools["photorec"] else "install Windows File Recovery / PhotoRec")
            return {
                "status": status,
                "risk": "HIGH — RAW or unallocated volume",
                "steps": [
                    "Do NOT format the drive yet (formatting overwrites directory metadata).",
                    f"Attempt recovery to a separate healthy drive using {rec_tool}.",
                    "Only after confirming recovery, consider repairing or reformatting with explicit approval.",
                ],
                "requires_approval": True,
            }
        return {
            "status": status,
            "risk": "MEDIUM — logical corruption repair modifies filesystem metadata",
            "steps": [
                f"1. Confirm target device identity for {drive} (model, capacity, serial).",
                f"2. Back up any accessible important files from {drive} to a healthy drive first.",
                f"3. Run approved repair: chkdsk {drive} /f (in Administrator terminal if required).",
                f"4. Re-run read-only scan chkdsk {drive} to verify 0 remaining errors.",
            ],
            "requires_approval": True,
        }

    def run_approved_repair(self, drive_letter: str, approved: bool = False) -> dict:
        """Execute `chkdsk <letter>: /f` ONLY with explicit owner approval."""
        denied = self._check_owner_auth()
        if denied:
            return {"ok": False, "error": denied}
        if not approved:
            return {"ok": False, "error": "Explicit user approval is required before running chkdsk /f."}
        ok_t, msg, dev = validate_safe_usb_target(drive_letter)
        if not ok_t or dev is None:
            return {"ok": False, "error": msg}

        dl = dev.drive_letter
        try:
            # Pipe "N" so Windows never forces a dismount without user consent.
            proc = subprocess.run(
                ["chkdsk", f"{dl}:", "/f"],
                input="N\n", capture_output=True, text=True, timeout=180.0,
                creationflags=_win_flags(),
            )
            out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
            needs_admin = "access is denied" in out.lower() or "insufficient privileges" in out.lower()
            status = STATUS_REPAIRED if (proc.returncode == 0 and not needs_admin) else STATUS_WARNING
            self.history.append({
                "action": "chkdsk_repair",
                "drive": f"{dl}:",
                "model": dev.model,
                "status": status,
                "returncode": proc.returncode,
            })
            return {
                "ok": proc.returncode == 0 and not needs_admin,
                "drive": f"{dl}:",
                "status": status,
                "needs_admin": needs_admin,
                "output_tail": "\n".join(out.splitlines()[-60:]),
                "returncode": proc.returncode,
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "chkdsk /f timed out after 180s."}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def recover_accessible_files(self, source_drive: str, dest_dir: str | Path) -> dict:
        """Safely copy accessible files from a USB drive to a separate healthy folder.

        Never recovers onto the same drive, never overwrites existing files,
        and verifies every copied file with SHA-256 checksums.
        """
        denied = self._check_owner_auth()
        if denied:
            return {"ok": False, "error": denied}
        ok_t, msg, dev = validate_safe_usb_target(source_drive)
        if not ok_t or dev is None:
            return {"ok": False, "error": msg}

        src_root = Path(f"{dev.drive_letter}:\\")
        dst_root = Path(dest_dir).resolve()
        if dst_root.drive.rstrip(":").upper() == dev.drive_letter:
            return {"ok": False, "error": "SAFETY BLOCK: Cannot recover files back onto the same source USB drive."}

        dst_root.mkdir(parents=True, exist_ok=True)
        copied = 0
        skipped = 0
        failed: list[dict] = []

        for item in src_root.rglob("*"):
            if not item.is_file():
                continue
            rel = item.relative_to(src_root)
            if str(rel).lower().startswith("system volume information"):
                skipped += 1
                continue
            target = dst_root / rel
            if target.exists():
                skipped += 1
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, target)
                if _sha256_file(item) != _sha256_file(target):
                    failed.append({"file": str(rel), "error": "SHA-256 checksum mismatch"})
                else:
                    copied += 1
            except Exception as e:
                failed.append({"file": str(rel), "error": str(e)})

        report = {
            "ok": len(failed) == 0,
            "source": str(src_root),
            "destination": str(dst_root),
            "copied": copied,
            "skipped": skipped,
            "failed": failed,
        }
        self.history.append({
            "action": "recover_files",
            "drive": f"{dev.drive_letter}:",
            "copied": copied,
            "failed_count": len(failed),
        })
        return report
