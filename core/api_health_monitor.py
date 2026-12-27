"""
core/api_health_monitor.py — Automatic API Health, Expiry & Failure Monitoring.

Monitors configured and actively used MIKEY API integrations using lightweight
read-only/metadata endpoints (no unnecessary paid generation calls).

EXPLICIT EXCLUSION:
  ElevenLabs (`elevenlabs`, `ELEVENLABS`, `elevenlabs@elevenlabs`) is strictly
  excluded from discovery, health checks, expiry checks, alerts, dashboard,
  monitoring logs/reports, and tests via `EXCLUDED_PROVIDERS`.
  This module never deletes, disables, or modifies ElevenLabs config or keys.

SECURITY:
  Never prints, logs, persists, returns, or transmits API keys or tokens.
  All error strings and history records pass through `_scrub_secrets()`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable, Optional

try:
    import httpx
    HAVE_HTTPX = True
except Exception:  # pragma: no cover
    httpx = None  # type: ignore[assignment]
    HAVE_HTTPX = False

# ── Centralized Configurable Exclusion List ──────────────────────────────────
# Normalized lowercase base IDs. Dynamic discovery can never re-add these.
EXCLUDED_PROVIDERS: frozenset[str] = frozenset({"elevenlabs"})

_CUSTOM_EXCLUSIONS: set[str] = set()

DEFAULT_INTERVAL_SECONDS = 900.0  # 15 minutes
DEFAULT_TIMEOUT_SECONDS = 8.0
MAX_HISTORY_ENTRIES = 100
BACKOFF_BASE_SECONDS = 30.0
BACKOFF_MAX_SECONDS = 900.0

_HISTORY_PATH = Path(__file__).resolve().parent.parent / "memory" / "api_health_history.json"
_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"

_SECRET_SCRUB_RE = re.compile(
    r"(?i)(ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|"
    r"AIza[0-9A-Za-z_\-]{12,}|sk-[A-Za-z0-9_\-]{12,}|"
    r"Bearer\s+[A-Za-z0-9_\-\.]{10,}|"
    r"([?&]key=)[^&\s\"']+)"
)


def _norm_id(provider_id: str) -> str:
    raw = str(provider_id or "").strip().lower()
    if "@" in raw:
        left, right = raw.split("@", 1)
        left, right = left.strip(), right.strip()
        # Local backends like `whisper@local` belong to the left-hand provider.
        if right == "local" and left:
            return left
        return right or left
    return raw


def is_excluded(provider_id: str) -> bool:
    """Return True if a provider ID matches the centralized exclusion list."""
    raw = str(provider_id or "").strip().lower()
    if not raw:
        return True
    blocked = EXCLUDED_PROVIDERS | _CUSTOM_EXCLUSIONS
    if raw in blocked:
        return True
    parts = [p.strip() for p in re.split(r"[@/:\s]+", raw) if p.strip()]
    for part in parts:
        if part in blocked or any(b in part for b in blocked):
            return True
    return False


def configure_exclusions(extra_ids: list[str] | set[str]) -> None:
    """Add extra provider IDs to the exclusion list (cannot remove core ones)."""
    _CUSTOM_EXCLUSIONS.clear()
    for item in extra_ids or ():
        n = str(item or "").strip().lower()
        if n:
            _CUSTOM_EXCLUSIONS.add(n)


def _scrub_secrets(text: str) -> str:
    """Remove any accidental API keys, tokens, or auth headers from text."""
    if not text:
        return ""

    def _repl(m: re.Match) -> str:
        g1 = m.group(2)
        if g1:
            return f"{g1}[REDACTED]"
        return "[REDACTED]"

    return _SECRET_SCRUB_RE.sub(_repl, str(text))


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _read_dotenv_map() -> dict[str, str]:
    out: dict[str, str] = {}
    if not _ENV_PATH.is_file():
        return out
    try:
        for raw in _ENV_PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            val = v.strip().strip('"').strip("'")
            if val:
                out[k.strip()] = val
    except OSError:
        pass
    return out


def _get_secret_value(env_key: str, cfg: dict, cred_key: str = "") -> str:
    """Read a credential value internally for health checking. Never return or log."""
    v = str(os.environ.get(env_key) or "").strip()
    if v:
        return v
    dotenv = _read_dotenv_map()
    v = str(dotenv.get(env_key) or "").strip()
    if v:
        return v
    if env_key == "GEMINI_API_KEY":
        v = str(cfg.get("gemini_api_key") or "").strip()
        if v:
            return v
    if env_key == "GITHUB_TOKEN":
        v = str(cfg.get("github_token") or "").strip()
        if v:
            return v
    creds = ((cfg.get("providers") or {}).get("creds") or {})
    if cred_key and cred_key in creds:
        entry = creds[cred_key]
        if isinstance(entry, dict):
            return str(entry.get("api_key") or entry.get("key") or entry.get("token") or "").strip()
        if isinstance(entry, str):
            return entry.strip()
    return ""


def _load_cfg_safe() -> dict:
    try:
        from memory.config_manager import load_api_keys
        data = load_api_keys()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


@dataclass
class ProviderHealth:
    id: str
    name: str
    kind: str = "api"
    status: str = "Unknown"            # Healthy | Warning | Failed | Unknown
    last_checked: str = "Never"
    last_success: str = "Never"
    latency_ms: int = 0
    error_category: str = ""           # auth_invalid | permission_denied | rate_limit_quota | server_error | network_error | missing_config | expired
    error_detail: str = ""
    recovery_steps: str = ""
    expiry_status: str = "Expiry date unknown"
    expiry_bucket: str = ""            # 7d | 3d | 24h | expired | ""
    http_status: int = 0
    configured: bool = False

    def to_dict(self) -> dict:
        d = asdict(self)
        d["error_detail"] = _scrub_secrets(d["error_detail"])
        return d


# ── Expiry Metadata Parsing ──────────────────────────────────────────────────

def parse_expiry_datetime(raw: str) -> Optional[datetime]:
    """Parse common HTTP / ISO expiry timestamps into timezone-aware UTC datetime."""
    s = str(raw or "").strip()
    if not s:
        return None
    # GitHub format: "2027-01-15 00:00:00 UTC" or ISO 8601
    for fmt in (
        "%Y-%m-%d %H:%M:%S %Z",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(s, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def evaluate_expiry(expiry_dt: Optional[datetime], now: Optional[datetime] = None) -> tuple[str, str, str]:
    """
    Evaluate expiry urgency.
    Returns (expiry_status_text, bucket, severity_override).
    severity_override is "" | "Warning" | "Failed".
    """
    if expiry_dt is None:
        return "Expiry date unknown", "", ""
    ref = now or datetime.now(timezone.utc)
    delta_s = (expiry_dt - ref).total_seconds()
    date_str = expiry_dt.strftime("%Y-%m-%d")
    if delta_s <= 0:
        return f"Expired on {date_str}", "expired", "Failed"
    if delta_s <= 86400:
        hours = max(1, int(delta_s // 3600))
        return f"Expiring in ~{hours}h ({date_str})", "24h", "Warning"
    if delta_s <= 3 * 86400:
        days = max(1, int(delta_s // 86400))
        return f"Expiring in {days}d ({date_str})", "3d", "Warning"
    if delta_s <= 7 * 86400:
        days = max(1, int(delta_s // 86400))
        return f"Expiring in {days}d ({date_str})", "7d", "Warning"
    return f"Expires {date_str}", "", ""


# ── Dynamic Provider Discovery ───────────────────────────────────────────────

def _whisper_cache_present() -> tuple[bool, str]:
    """Check local faster-whisper cache on disk without loading the model into RAM."""
    roots = [
        Path.home() / ".cache" / "huggingface" / "hub",
        Path(os.environ.get("HF_HOME", "")) / "hub" if os.environ.get("HF_HOME") else None,
    ]
    for root in roots:
        if not root or not root.is_dir():
            continue
        for snap_dir in root.glob("models--Systran--faster-whisper-*"):
            for mbin in snap_dir.rglob("model.bin"):
                try:
                    if mbin.stat().st_size > 1_000_000:
                        return True, f"Cached model found: {snap_dir.name}"
                except OSError:
                    continue
    return False, "No complete local faster-whisper model.bin snapshot found."


def discover_providers(
    cfg: Optional[dict] = None,
    dotenv: Optional[dict[str, str]] = None,
    extra_providers: Optional[list[dict]] = None,
) -> list[dict]:
    """
    Dynamically discover configured and actively used MIKEY API integrations.
    Strictly skips anything matching `is_excluded()` (including ElevenLabs).
    Never includes secret values in returned dicts.
    """
    data = cfg if cfg is not None else _load_cfg_safe()
    env_map = dotenv if dotenv is not None else _read_dotenv_map()
    creds = ((data.get("providers") or {}).get("creds") or {})

    found: dict[str, dict] = {}

    def _add(pid: str, name: str, kind: str, configured: bool, **meta):
        if is_excluded(pid) or is_excluded(name):
            return
        key = _norm_id(pid)
        if is_excluded(key):
            return
        if key not in found or (configured and not found[key].get("configured")):
            entry = {
                "id": key,
                "name": name,
                "kind": kind,
                "configured": bool(configured),
            }
            entry.update(meta)
            found[key] = entry

    # Core known integrations
    or_configured = bool(
        os.environ.get("OPENROUTER_API_KEY")
        or env_map.get("OPENROUTER_API_KEY")
        or creds.get("openai_compat@openrouter")
    )
    _add("openrouter", "OpenRouter", "openai_compat", or_configured,
         base_url=env_map.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"),
         env_key="OPENROUTER_API_KEY", cred_key="openai_compat@openrouter")

    gem_configured = bool(
        os.environ.get("GEMINI_API_KEY")
        or env_map.get("GEMINI_API_KEY")
        or data.get("gemini_api_key")
        or creds.get("openai_compat@gemini")
    )
    _add("gemini", "Google Gemini", "gemini", gem_configured,
         env_key="GEMINI_API_KEY", cred_key="openai_compat@gemini")

    gh_configured = bool(
        os.environ.get("GITHUB_TOKEN")
        or env_map.get("GITHUB_TOKEN")
        or data.get("github_token")
    )
    _add("github", "GitHub API", "github", gh_configured,
         env_key="GITHUB_TOKEN")

    wh_cached, _ = _whisper_cache_present()
    wh_configured = bool(wh_cached or creds.get("whisper@local"))
    _add("whisper", "Whisper (Local STT)", "local_whisper", wh_configured)

    # Dynamic discovery from config/api_keys.json providers.creds
    for cred_id, val in creds.items():
        if is_excluded(cred_id):
            continue
        base = _norm_id(cred_id)
        if base in found or is_excluded(base):
            continue
        has_val = bool(val)
        label = base.replace("_", " ").title()
        base_url = ""
        if isinstance(val, dict):
            base_url = str(val.get("base_url") or "")
        _add(base, label, "openai_compat" if base_url else "generic", has_val,
             base_url=base_url, cred_key=cred_id)

    # Dynamic discovery from .env *_API_KEY / *_TOKEN entries
    for k in sorted(env_map.keys()):
        if not (k.endswith("_API_KEY") or k.endswith("_TOKEN")):
            continue
        stem = re.sub(r"_(API_KEY|TOKEN)$", "", k).lower()
        if is_excluded(stem) or is_excluded(k):
            continue
        if stem in found:
            continue
        _add(stem, stem.replace("_", " ").title(), "env_api", True, env_key=k)

    # Optional extra injected providers (also filtered through exclusion!)
    for ep in extra_providers or ():
        pid = str(ep.get("id") or ep.get("name") or "")
        if is_excluded(pid) or is_excluded(str(ep.get("name") or "")):
            continue
        _add(
            pid,
            str(ep.get("name") or pid.title()),
            str(ep.get("kind") or "generic"),
            bool(ep.get("configured", True)),
            base_url=str(ep.get("base_url") or ""),
        )

    return list(found.values())


# ── Lightweight HTTP Transport Wrapper ───────────────────────────────────────

@dataclass
class HttpResponse:
    status_code: int
    headers: dict[str, str]
    text: str = ""


def _default_http_get(url: str, headers: dict[str, str], timeout: float) -> HttpResponse:
    if not HAVE_HTTPX:
        raise RuntimeError("httpx is not installed")
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        r = client.get(url, headers=headers)
        hdrs = {k.lower(): v for k, v in r.headers.items()}
        return HttpResponse(status_code=r.status_code, headers=hdrs, text=(r.text or "")[:1024])


def _classify_http_status(status: int, provider_name: str) -> tuple[str, str, str, str]:
    """Return (health_status, error_category, detail, recovery_steps)."""
    if status == 401:
        return (
            "Failed", "auth_invalid",
            f"{provider_name} returned HTTP 401 (invalid or expired credentials).",
            f"Verify or rotate your {provider_name} API key/token in .env or Engine & Providers.",
        )
    if status == 403:
        return (
            "Failed", "permission_denied",
            f"{provider_name} returned HTTP 403 (access denied or insufficient permissions).",
            f"Check {provider_name} token scopes, account access, or billing permissions.",
        )
    if status == 429:
        return (
            "Warning", "rate_limit_quota",
            f"{provider_name} returned HTTP 429 (rate limit or quota exceeded).",
            f"Wait for the {provider_name} quota/rate limit to reset or switch to a fallback provider.",
        )
    if 500 <= status < 600:
        return (
            "Failed", "server_error",
            f"{provider_name} returned HTTP {status} (provider server error).",
            f"Temporary {provider_name} outage. MIKEY will retry automatically with backoff.",
        )
    return (
        "Failed", f"http_{status}",
        f"{provider_name} returned unexpected HTTP {status}.",
        f"Check {provider_name} status page and endpoint configuration.",
    )


# ── Windows Desktop Notification ─────────────────────────────────────────────

def send_windows_notification(title: str, message: str) -> bool:
    """Best-effort native Windows toast notification without extra packages."""
    if sys.platform != "win32":
        return False
    safe_title = _scrub_secrets(title).replace("'", "''")[:120]
    safe_msg = _scrub_secrets(message).replace("'", "''")[:280]
    ps_script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
        "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
        "$n = $t.GetElementsByTagName('text'); "
        f"$n.Item(0).AppendChild($t.CreateTextNode('{safe_title}')) > $null; "
        f"$n.Item(1).AppendChild($t.CreateTextNode('{safe_msg}')) > $null; "
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($t); "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('MIKEY AI Assistant').Show($toast)"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            capture_output=True, text=True, timeout=6,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        return proc.returncode == 0
    except Exception:
        return False


# ── Main Monitor Engine ──────────────────────────────────────────────────────

class APIHealthMonitor:
    """
    Background API health, expiry & failure monitor.

    - Checks configured providers on startup, every 15 minutes, and on-use.
    - Never checks, logs, alerts, or displays ElevenLabs.
    - Deduplicates repeated alerts for the same unresolved issue.
    - Persists non-secret issue history across restarts.
    """

    def __init__(
        self,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        http_get: Optional[Callable[[str, dict[str, str], float], HttpResponse]] = None,
        notifier: Optional[Callable[[str, str], bool]] = None,
        on_alert: Optional[Callable[[dict], None]] = None,
        on_update: Optional[Callable[[list[dict]], None]] = None,
        on_voice_alert: Optional[Callable[[str], None]] = None,
        on_whatsapp_alert: Optional[Callable[[str], None]] = None,
        voice_alerts_enabled: bool = False,
        history_path: Optional[Path] = None,
        extra_providers: Optional[list[dict]] = None,
    ):
        self.interval_seconds = max(5.0, float(interval_seconds))
        self.timeout_seconds = max(1.0, float(timeout_seconds))
        self._http_get = http_get or _default_http_get
        self._notifier = notifier or send_windows_notification
        self._on_alert = on_alert
        self._on_update = on_update
        self._on_voice_alert = on_voice_alert
        self._on_whatsapp_alert = on_whatsapp_alert
        self.voice_alerts_enabled = bool(voice_alerts_enabled)
        self._history_path = Path(history_path) if history_path else _HISTORY_PATH
        self._extra_providers = extra_providers or []

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._results: dict[str, ProviderHealth] = {}
        self._history: list[dict] = []
        self._active_alerts: set[tuple[str, str]] = set()
        self._consecutive_failures: dict[str, int] = {}
        self._next_check_ts: dict[str, float] = {}
        self._load_state()

    # ── Persistence (Non-Secret Metadata Only) ───────────────────────────────

    def _load_state(self) -> None:
        if not self._history_path.is_file():
            return
        try:
            raw = json.loads(self._history_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            hist = raw.get("history") or []
            if isinstance(hist, list):
                self._history = [
                    h for h in hist[-MAX_HISTORY_ENTRIES:]
                    if isinstance(h, dict) and not is_excluded(str(h.get("provider_id") or ""))
                ]
            saved = raw.get("providers") or {}
            if isinstance(saved, dict):
                for pid, pd in saved.items():
                    if is_excluded(pid) or pid == "local" or not isinstance(pd, dict):
                        continue
                    try:
                        self._results[pid] = ProviderHealth(**{
                            k: pd[k] for k in ProviderHealth.__dataclass_fields__ if k in pd
                        })
                    except Exception:
                        continue
        except Exception:
            pass

    def _save_state(self) -> None:
        try:
            self._history_path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                payload = {
                    "updated_at": _now_iso(),
                    "providers": {
                        pid: ph.to_dict()
                        for pid, ph in self._results.items()
                        if not is_excluded(pid)
                    },
                    "history": self._history[-MAX_HISTORY_ENTRIES:],
                }
            self._history_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    # ── Single Provider Check ────────────────────────────────────────────────

    def check_provider(
        self,
        provider: dict | str,
        *,
        force: bool = True,
        cfg: Optional[dict] = None,
    ) -> Optional[ProviderHealth]:
        """Run a lightweight health & expiry check for one provider."""
        if isinstance(provider, str):
            if is_excluded(provider):
                return None
            disc = discover_providers(cfg=cfg, extra_providers=self._extra_providers)
            match = next((d for d in disc if d["id"] == _norm_id(provider)), None)
            if match is None:
                return None
            p = match
        else:
            p = provider

        pid = _norm_id(str(p.get("id") or ""))
        name = str(p.get("name") or pid.title())
        if is_excluded(pid) or is_excluded(name):
            return None

        now_ts = time.monotonic()
        with self._lock:
            if not force and now_ts < self._next_check_ts.get(pid, 0.0):
                return self._results.get(pid)
            prev = self._results.get(pid)

        prev_success = prev.last_success if prev else "Never"
        kind = str(p.get("kind") or "generic")
        configured = bool(p.get("configured", False))
        checked_at = _now_iso()
        ph = ProviderHealth(
            id=pid,
            name=name,
            kind=kind,
            last_checked=checked_at,
            last_success=prev_success,
            configured=configured,
        )

        # Local Whisper STT check (no network call, no model loaded into RAM)
        if kind == "local_whisper":
            t0 = time.monotonic()
            cached, detail = _whisper_cache_present()
            ph.latency_ms = int((time.monotonic() - t0) * 1000)
            ph.expiry_status = "Local model (no expiry)"
            if cached:
                ph.status = "Healthy"
                ph.last_success = checked_at
                ph.error_detail = ""
            else:
                ph.status = "Warning"
                ph.error_category = "missing_config"
                ph.error_detail = detail
                ph.recovery_steps = "Run MIKEY voice setup to download Systran/faster-whisper-base."
            return self._record_result(ph)

        if not configured:
            ph.status = "Warning"
            ph.error_category = "missing_config"
            ph.error_detail = f"{name} is not configured (missing API key/token)."
            ph.recovery_steps = f"Add the {name} API key/token in .env or Engine & Providers."
            return self._record_result(ph)

        # Resolve endpoint + headers without exposing secret values
        data = cfg if cfg is not None else _load_cfg_safe()
        url = ""
        headers: dict[str, str] = {"User-Agent": "MIKEY-AI-Assistant"}

        if pid == "openrouter":
            tok = _get_secret_value("OPENROUTER_API_KEY", data, "openai_compat@openrouter")
            if not tok:
                ph.status = "Warning"
                ph.error_category = "missing_config"
                ph.error_detail = "OpenRouter API key is missing."
                ph.recovery_steps = "Set OPENROUTER_API_KEY in .env."
                return self._record_result(ph)
            base = str(p.get("base_url") or "https://openrouter.ai/api/v1").rstrip("/")
            url = f"{base}/auth/key"
            headers["Authorization"] = f"Bearer {tok}"

        elif pid == "gemini":
            tok = _get_secret_value("GEMINI_API_KEY", data, "openai_compat@gemini")
            if not tok:
                ph.status = "Warning"
                ph.error_category = "missing_config"
                ph.error_detail = "Google Gemini API key is missing."
                ph.recovery_steps = "Set GEMINI_API_KEY in .env or config/api_keys.json."
                return self._record_result(ph)
            url = "https://generativelanguage.googleapis.com/v1beta/models"
            headers["x-goog-api-key"] = tok

        elif pid == "github":
            tok = _get_secret_value("GITHUB_TOKEN", data)
            if not tok:
                ph.status = "Warning"
                ph.error_category = "missing_config"
                ph.error_detail = "GitHub PAT is missing."
                ph.recovery_steps = "Set GITHUB_TOKEN in .env."
                return self._record_result(ph)
            url = "https://api.github.com/user"
            headers["Authorization"] = f"Bearer {tok}"
            headers["Accept"] = "application/vnd.github+json"
            headers["X-GitHub-Api-Version"] = "2022-11-28"

        else:
            env_key = str(p.get("env_key") or f"{pid.upper()}_API_KEY")
            tok = _get_secret_value(env_key, data, str(p.get("cred_key") or ""))
            base_url = str(p.get("base_url") or "").rstrip("/")
            if not base_url:
                ph.status = "Healthy" if tok else "Warning"
                ph.last_success = checked_at if tok else prev_success
                ph.error_category = "" if tok else "missing_config"
                ph.error_detail = "" if tok else f"{name} credential not found."
                ph.recovery_steps = "" if tok else f"Set {env_key} in .env."
                return self._record_result(ph)
            url = f"{base_url}/models"
            if tok:
                headers["Authorization"] = f"Bearer {tok}"

        # Perform lightweight HTTP request
        t0 = time.monotonic()
        try:
            resp = self._http_get(url, headers, self.timeout_seconds)
            ph.latency_ms = int((time.monotonic() - t0) * 1000)
            ph.http_status = int(resp.status_code)

            # Inspect expiry metadata from response headers when exposed
            exp_raw = (
                resp.headers.get("github-authentication-token-expiration")
                or resp.headers.get("x-token-expires")
                or resp.headers.get("x-api-key-expires")
                or ""
            )
            exp_dt = parse_expiry_datetime(exp_raw)
            exp_text, exp_bucket, exp_sev = evaluate_expiry(exp_dt)
            ph.expiry_status = exp_text
            ph.expiry_bucket = exp_bucket

            if 200 <= ph.http_status < 300:
                ph.status = "Healthy"
                ph.last_success = checked_at
                ph.error_category = ""
                ph.error_detail = ""
                ph.recovery_steps = ""
                if exp_sev:
                    ph.status = exp_sev
                    ph.error_category = "expired" if exp_bucket == "expired" else f"expiry_{exp_bucket}"
                    ph.error_detail = f"{name} credential {exp_text.lower()}."
                    ph.recovery_steps = f"Rotate/renew your {name} API key or token before expiry."
            else:
                st, cat, det, rec = _classify_http_status(ph.http_status, name)
                ph.status = st
                ph.error_category = cat
                ph.error_detail = _scrub_secrets(det)
                ph.recovery_steps = rec
        except Exception as e:
            ph.latency_ms = int((time.monotonic() - t0) * 1000)
            ph.status = "Failed"
            ph.error_category = "network_error"
            ph.error_detail = _scrub_secrets(
                f"{name} connection/timeout failure ({type(e).__name__})."
            )
            ph.recovery_steps = "Check internet connectivity, DNS, firewall, or proxy settings."

        return self._record_result(ph)

    def _record_result(self, ph: ProviderHealth) -> ProviderHealth:
        if is_excluded(ph.id):
            return ph
        now_ts = time.monotonic()
        alerts_to_send: list[dict] = []

        with self._lock:
            self._results[ph.id] = ph

            if ph.status == "Healthy":
                self._consecutive_failures[ph.id] = 0
                self._next_check_ts[ph.id] = now_ts + self.interval_seconds
                # Clear deduplication entries for this provider so future failures re-alert
                self._active_alerts = {a for a in self._active_alerts if a[0] != ph.id}
            else:
                fails = self._consecutive_failures.get(ph.id, 0) + 1
                self._consecutive_failures[ph.id] = fails
                # Exponential backoff for transient failures (network/server/rate-limit)
                if ph.error_category in ("network_error", "server_error", "rate_limit_quota"):
                    delay = min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * (2 ** min(fails - 1, 5)))
                else:
                    delay = self.interval_seconds
                self._next_check_ts[ph.id] = now_ts + delay

                alert_key = (ph.id, ph.error_category or ph.status.lower())
                if alert_key not in self._active_alerts:
                    self._active_alerts.add(alert_key)
                    impact = f"{ph.name} features may fail or degrade until resolved."
                    msg = (
                        f"MIKEY ALERT: {ph.error_detail} {impact} "
                        f"Fix: {ph.recovery_steps}"
                    )
                    alert = {
                        "provider_id": ph.id,
                        "provider_name": ph.name,
                        "status": ph.status,
                        "error_category": ph.error_category,
                        "error_detail": _scrub_secrets(ph.error_detail),
                        "recovery_steps": ph.recovery_steps,
                        "detected_at": ph.last_checked,
                        "expiry_status": ph.expiry_status,
                        "message": _scrub_secrets(msg),
                    }
                    self._history.append(alert)
                    if len(self._history) > MAX_HISTORY_ENTRIES:
                        self._history = self._history[-MAX_HISTORY_ENTRIES:]
                    alerts_to_send.append(alert)

        self._save_state()

        for alert in alerts_to_send:
            self._dispatch_alert(alert)

        if self._on_update is not None:
            try:
                self._on_update(self.get_results())
            except Exception:
                pass
        return ph

    def _dispatch_alert(self, alert: dict) -> None:
        title = f"MIKEY ALERT: {alert['provider_name']}"
        msg = _scrub_secrets(alert["message"])
        try:
            self._notifier(title, msg)
        except Exception:
            pass
        if self._on_alert is not None:
            try:
                self._on_alert(alert)
            except Exception:
                pass
        if self.voice_alerts_enabled and alert.get("status") == "Failed" and self._on_voice_alert is not None:
            try:
                self._on_voice_alert(msg)
            except Exception:
                pass
        if self._on_whatsapp_alert is not None:
            try:
                self._on_whatsapp_alert(msg)
            except Exception:
                pass

    # ── Batch & On-Use Checks ────────────────────────────────────────────────

    def check_all(self, *, force: bool = True) -> list[dict]:
        """Discover and check all non-excluded providers."""
        providers = discover_providers(extra_providers=self._extra_providers)
        out: list[dict] = []
        for p in providers:
            if is_excluded(p["id"]):
                continue
            res = self.check_provider(p, force=force)
            if res is not None:
                out.append(res.to_dict())
        return out

    def check_on_use(self, provider_id: str) -> Optional[dict]:
        """Check a provider when MIKEY actually uses it (respects backoff window)."""
        if is_excluded(provider_id):
            return None
        res = self.check_provider(provider_id, force=False)
        return res.to_dict() if res is not None else None

    # ── Readouts ─────────────────────────────────────────────────────────────

    def get_results(self) -> list[dict]:
        with self._lock:
            return [
                ph.to_dict()
                for pid, ph in sorted(self._results.items())
                if not is_excluded(pid)
            ]

    def get_history(self, limit: int = 50) -> list[dict]:
        with self._lock:
            items = [
                h for h in self._history
                if not is_excluded(str(h.get("provider_id") or ""))
            ]
            return list(reversed(items[-max(1, min(MAX_HISTORY_ENTRIES, limit)):]))

    def is_running(self) -> bool:
        t = self._thread
        return bool(t is not None and t.is_alive() and not self._stop_event.is_set())

    # ── Background Lifecycle (Single-Instance Guard) ─────────────────────────

    def start(self, run_initial_check: bool = True) -> bool:
        """Start the 15-minute background monitor thread. Prevents duplicates."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop,
                args=(run_initial_check,),
                name="mikey-api-health-monitor",
                daemon=True,
            )
            self._thread.start()
            return True

    def stop(self, timeout: float = 2.0) -> None:
        """Cleanly stop the background monitor thread with no leaks."""
        self._stop_event.set()
        with self._lock:
            t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=max(0.1, timeout))
        with self._lock:
            if self._thread is t and (t is None or not t.is_alive()):
                self._thread = None

    def _loop(self, run_initial_check: bool) -> None:
        if run_initial_check and not self._stop_event.is_set():
            try:
                self.check_all(force=True)
            except Exception:
                pass
        while not self._stop_event.wait(timeout=self.interval_seconds):
            try:
                self.check_all(force=False)
            except Exception:
                pass
