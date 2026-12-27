"""
core/offline_mode.py — Internet-Aware Hybrid Offline / Online Mode Manager.

Rules:
- Detects internet connectivity safely (fast TCP probe, zero paid API calls).
- Detects local Ollama installation (`E:\\Ollama\\ollama.exe` or PATH) and
  locally installed models without ever downloading models.
- Never depends on OpenRouter, Gemini, or any cloud API when offline.
- Never blocks offline tasks due to online provider failures.
- Never crashes or freezes during provider switching.
- Never modifies or repairs USB E: drive.
- Never exposes, logs, or modifies API keys.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

try:
    import httpx
    HAVE_HTTPX = True
except Exception:  # pragma: no cover
    httpx = None  # type: ignore[assignment]
    HAVE_HTTPX = False

DEFAULT_USB_DRIVE = "E"
DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:3b"
DEFAULT_OLLAMA_EXE = Path(r"E:\Ollama\ollama.exe")
DEFAULT_OLLAMA_MODELS = Path(r"E:\OllamaModels")
C_OLLAMA_MODELS = Path.home() / ".ollama" / "models"


@dataclass
class ModeDecision:
    mode: str                 # "offline" | "online"
    provider: str             # "ollama" | "openrouter" | "gemini" | "local_only" | "none"
    model: str
    usb_connected: bool
    usb_healthy: bool
    usb_status: str
    ollama_running: bool
    model_available: bool
    reason: str
    internet_available: bool = True
    unavailable_services: list[str] = field(default_factory=list)
    status_label: str = "Cloud — Connected"
    ollama_exe: str = ""
    installed_models: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def find_ollama_executable() -> str:
    """Locate `ollama.exe` in PATH or known install locations (incl. E:\\Ollama)."""
    in_path = shutil.which("ollama")
    if in_path:
        return in_path
    candidates = [
        DEFAULT_OLLAMA_EXE,
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Ollama" / "ollama.exe",
    ]
    for c in candidates:
        try:
            if c.is_file():
                return str(c)
        except OSError:
            continue
    return ""


def _pick_models_dir() -> Optional[Path]:
    """Choose the safest existing models directory without touching corrupt USB."""
    try:
        if C_OLLAMA_MODELS.is_dir() and any(C_OLLAMA_MODELS.rglob("blobs/*")):
            return C_OLLAMA_MODELS
    except OSError:
        pass
    try:
        if DEFAULT_OLLAMA_MODELS.is_dir() and any(DEFAULT_OLLAMA_MODELS.rglob("blobs/*")):
            return DEFAULT_OLLAMA_MODELS
    except OSError:
        pass
    return None


def start_ollama_server(url: str = DEFAULT_OLLAMA_URL, timeout: float = 15.0) -> tuple[bool, str]:
    """Start `ollama serve` from the discovered executable without downloading models."""
    running, _, _ = check_ollama_server(url, timeout=1.5)
    if running:
        return True, "Ollama is already running."
    exe = find_ollama_executable()
    if not exe:
        return False, "Ollama executable not found in PATH or E:\\Ollama\\ollama.exe."

    env = dict(os.environ)
    models_dir = _pick_models_dir()
    if models_dir is not None:
        env["OLLAMA_MODELS"] = str(models_dir)

    try:
        kwargs: dict = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "env": env,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        subprocess.Popen([exe, "serve"], **kwargs)
    except Exception as e:
        return False, f"Failed to launch Ollama ({exe}): {e}"

    deadline = time.monotonic() + max(2.0, timeout)
    while time.monotonic() < deadline:
        time.sleep(0.8)
        ok, _, _ = check_ollama_server(url, timeout=1.5)
        if ok:
            return True, f"Ollama started from {exe}."
    return False, f"Ollama launched from {exe} but did not respond within {timeout:.0f}s."


def _read_dotenv_present(key_name: str) -> bool:
    if str(os.environ.get(key_name) or "").strip():
        return True
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.is_file():
        return False
    try:
        for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key_name and v.strip().strip('"').strip("'"):
                return True
    except OSError:
        pass
    return False


def _online_fallback_provider() -> str:
    """Return 'openrouter', 'gemini', or 'none' without ever exposing key values."""
    if _read_dotenv_present("OPENROUTER_API_KEY"):
        return "openrouter"
    try:
        from memory.config_manager import load_api_keys
        cfg = load_api_keys()
        if str(cfg.get("gemini_api_key") or "").strip():
            return "gemini"
    except Exception:
        pass
    if _read_dotenv_present("GEMINI_API_KEY"):
        return "gemini"
    return "none"


def check_internet(timeout: float = 2.0) -> bool:
    """Fast, safe TCP connectivity check (zero paid API calls, no DNS stall)."""
    for host, port in (("1.1.1.1", 53), ("8.8.8.8", 53)):
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def check_usb_drive(drive_letter: str = DEFAULT_USB_DRIVE, timeout: float = 2.5) -> tuple[bool, bool, str]:
    """
    Safely check USB drive presence and Windows volume health with a strict timeout.
    Returns (connected, healthy, status_text). Never writes to the USB drive.
    """
    dl = (drive_letter or "E").strip().rstrip(":\\").upper()
    if sys.platform != "win32":
        p = Path(f"/{dl}")
        return (p.exists(), p.exists(), "mounted" if p.exists() else "disconnected")

    ps = (
        f"$v = Get-Volume -DriveLetter '{dl}' -ErrorAction SilentlyContinue; "
        "if (-not $v) { 'DISCONNECTED' } else { "
        "'{0}|{1}|{2}' -f $v.FileSystemLabel, $v.HealthStatus, $v.OperationalStatus }"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        out = (proc.stdout or "").strip()
        if not out or out == "DISCONNECTED":
            return False, False, "disconnected"
        parts = out.split("|")
        label = parts[0] if len(parts) > 0 else dl
        health = parts[1] if len(parts) > 1 else "Unknown"
        op = parts[2] if len(parts) > 2 else "Unknown"
        is_healthy = health.lower() == "healthy" and op.lower() in ("ok", "online")
        return True, is_healthy, f"{label} ({health} / {op})"
    except subprocess.TimeoutExpired:
        return True, False, "timeout (drive I/O stalled)"
    except Exception as e:
        return False, False, f"error ({type(e).__name__})"


def list_local_ollama_models(url: str = DEFAULT_OLLAMA_URL, timeout: float = 2.0) -> list[str]:
    """Return locally installed Ollama model names without downloading anything."""
    if not HAVE_HTTPX:
        return []
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.get(url.rstrip("/") + "/api/tags")
        if r.status_code != 200:
            return []
        data = r.json()
        return [str(m.get("name") or "") for m in (data.get("models") or []) if m.get("name")]
    except Exception:
        return []


def check_ollama_server(
    url: str = DEFAULT_OLLAMA_URL,
    model: str = DEFAULT_OLLAMA_MODEL,
    timeout: float = 2.0,
) -> tuple[bool, bool, str]:
    """
    Check if Ollama is reachable and whether `model` (or any local model) is installed.
    Never downloads models. Returns (running, model_available, detail).
    """
    if not HAVE_HTTPX:
        return False, False, "httpx not installed"
    tags_url = url.rstrip("/") + "/api/tags"
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.get(tags_url)
        if r.status_code != 200:
            return False, False, f"HTTP {r.status_code}"
        data = r.json()
        models = [str(m.get("name") or "") for m in (data.get("models") or []) if m.get("name")]
        target = model.strip().lower()
        found = any(m.lower() == target or m.lower().startswith(target + ":") for m in models)
        if found:
            return True, True, f"Model '{model}' ready."
        if models:
            return True, True, f"Using installed model '{models[0]}'."
        return True, False, f"Model '{model}' not installed locally (auto-download disabled)."
    except Exception as e:
        return False, False, f"Ollama unreachable ({type(e).__name__})."


def select_active_mode(
    drive_letter: str = DEFAULT_USB_DRIVE,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    model: str = DEFAULT_OLLAMA_MODEL,
    allow_warning_drive: bool = False,
    usb_checker: Optional[Callable[[], tuple[bool, bool, str]]] = None,
    ollama_checker: Optional[Callable[[], tuple[bool, bool, str]]] = None,
    online_provider_fn: Optional[Callable[[], str]] = None,
    internet_checker: Optional[Callable[[], bool]] = None,
) -> ModeDecision:
    """
    Decide automatically between Offline (Ollama) and Online (Cloud) modes.

    Status labels:
      - "Ollama — Offline Ready"        : offline + local Ollama serving model
      - "Ollama — Running"              : online + local Ollama serving model
      - "Cloud — Connected"             : online + OpenRouter/Gemini configured
      - "Offline — Local AI Unavailable": offline + local Ollama unavailable
    """
    inet_ok = internet_checker() if internet_checker else check_internet()
    usb_conn, usb_ok, usb_st = (usb_checker() if usb_checker else check_usb_drive(drive_letter))
    ol_run, ol_model, ol_st = (ollama_checker() if ollama_checker else check_ollama_server(ollama_url, model))
    fallback = online_provider_fn() if online_provider_fn else _online_fallback_provider()
    exe = find_ollama_executable()
    installed = list_local_ollama_models(ollama_url) if ol_run and ollama_checker is None else ([model] if ol_model else [])
    chosen_model = model if (not installed or model in installed) else installed[0]

    unavailable: list[str] = []
    if not inet_ok:
        unavailable.extend(["OpenRouter AI", "Google Gemini", "Web Search", "WhatsApp", "Online TTS"])
    if not usb_conn:
        unavailable.append(f"USB {drive_letter}: (disconnected)")
    elif not usb_ok and not allow_warning_drive:
        unavailable.append(f"USB {drive_letter}: ({usb_st})")
    if not ol_run:
        unavailable.append("Ollama Local AI (not running)")
    elif not ol_model:
        unavailable.append(f"Ollama model {model} (not available)")

    # Case 1: Internet unavailable -> strictly OFFLINE (never depends on cloud APIs!)
    if not inet_ok:
        if ol_run and ol_model:
            return ModeDecision(
                mode="offline",
                provider="ollama",
                model=chosen_model,
                usb_connected=usb_conn,
                usb_healthy=usb_ok,
                usb_status=usb_st,
                ollama_running=True,
                model_available=True,
                internet_available=False,
                unavailable_services=unavailable,
                status_label="Ollama — Offline Ready",
                ollama_exe=exe,
                installed_models=installed,
                reason=f"Offline — using local Ollama ({chosen_model}). No cloud API calls.",
            )
        return ModeDecision(
            mode="offline",
            provider="local_only",
            model="",
            usb_connected=usb_conn,
            usb_healthy=usb_ok,
            usb_status=usb_st,
            ollama_running=ol_run,
            model_available=ol_model,
            internet_available=False,
            unavailable_services=unavailable,
            status_label="Offline — Local AI Unavailable",
            ollama_exe=exe,
            installed_models=installed,
            reason="Offline — Local AI Unavailable. Start Ollama to enable local chat (notes/reminders/files still work).",
        )

    # Case 2: Internet available -> ONLINE (report "Ollama — Running" if Ollama is also live)
    if fallback != "none":
        return ModeDecision(
            mode="online",
            provider=fallback,
            model="openrouter/free" if fallback == "openrouter" else "gemini",
            usb_connected=usb_conn,
            usb_healthy=usb_ok,
            usb_status=usb_st,
            ollama_running=ol_run,
            model_available=ol_model,
            internet_available=True,
            unavailable_services=unavailable,
            status_label="Ollama — Running" if (ol_run and ol_model) else "Cloud — Connected",
            ollama_exe=exe,
            installed_models=installed,
            reason=(
                f"Online ({fallback})"
                + (f" | Local Ollama ({chosen_model}) also running." if (ol_run and ol_model) else ".")
                + (f" Unavailable: {', '.join(unavailable)}." if unavailable else "")
            ),
        )

    # Case 3: Internet up, no cloud keys configured -> use local Ollama if running
    if ol_run and ol_model:
        return ModeDecision(
            mode="offline",
            provider="ollama",
            model=chosen_model,
            usb_connected=usb_conn,
            usb_healthy=usb_ok,
            usb_status=usb_st,
            ollama_running=True,
            model_available=True,
            internet_available=True,
            unavailable_services=unavailable + ["Online AI keys missing"],
            status_label="Ollama — Running",
            ollama_exe=exe,
            installed_models=installed,
            reason=f"No cloud API keys — using local Ollama ({chosen_model}).",
        )

    return ModeDecision(
        mode="offline",
        provider="local_only",
        model="",
        usb_connected=usb_conn,
        usb_healthy=usb_ok,
        usb_status=usb_st,
        ollama_running=ol_run,
        model_available=ol_model,
        internet_available=True,
        unavailable_services=unavailable + ["Online AI keys missing"],
        status_label="Offline — Local AI Unavailable",
        ollama_exe=exe,
        installed_models=installed,
        reason="No cloud API keys and Ollama is not running. Start Ollama to chat locally.",
    )
