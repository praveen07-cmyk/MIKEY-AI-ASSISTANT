"""
core/ai_dev_hub.py — Master AI Development & Multi-Tool Intelligence Hub.

Reuses MIKEY's existing components instead of duplicating them:
- `core.gemini` (Gemini Live + REST timeout/fallback ladder)
- `providers.registry` / `providers.llm_openai` (OpenAI-compatible & local runtimes)
- `core.project_intel` (AST indexing, dependency graph, health score, checkpoints)
- `core.owner_security` (Owner auth gate for privileged actions)
- `core.confirm` (Human-in-the-loop confirmation for destructive operations)

HONEST INTEGRATION PRINCIPLE:
- Every provider/tool status is checked dynamically against actual keys, binaries,
  or local ports. Unavailable integrations are reported as unavailable — never
  simulated or falsely marked connected.
- API keys are never logged, cached in plaintext task files, or returned to UI.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from core.project_intel import CheckpointManager, ProjectIndex, resolve_safe_path

try:
    import httpx
    HAVE_HTTPX = True
except Exception:  # pragma: no cover
    httpx = None  # type: ignore[assignment]
    HAVE_HTTPX = False


# ── 10 Intelligent Task Modes ────────────────────────────────────────────────

TASK_MODES: dict[str, dict] = {
    "ai_developer": {
        "label": "AI Developer Mode",
        "tier": "smart",
        "preferred_providers": ("gemini", "claude", "openai", "deepseek", "local_llm"),
        "tools": ("project_intel", "antigravity", "git", "testing"),
        "system": (
            "You are MIKEY in AI Developer Mode. Write clean, minimal, well-structured "
            "production code. Respect existing architecture and verify changes carefully."
        ),
    },
    "mastermind": {
        "label": "Mastermind Mode",
        "tier": "smart",
        "preferred_providers": ("claude", "gemini", "openai", "deepseek"),
        "tools": ("project_intel", "antigravity", "research"),
        "system": (
            "You are MIKEY in Mastermind Mode. Break complex goals into clear, ordered "
            "subtasks, architecture decisions, risks, tool assignments, and acceptance checks."
        ),
    },
    "debugging": {
        "label": "Debugging Mode",
        "tier": "smart",
        "preferred_providers": ("gemini", "claude", "openai", "deepseek"),
        "tools": ("project_intel", "testing", "git"),
        "system": (
            "You are MIKEY in Debugging Mode. Diagnose root causes from actual errors and "
            "code context. Propose the smallest safe fix and exact verification steps."
        ),
    },
    "research": {
        "label": "Research Mode",
        "tier": "search",
        "preferred_providers": ("gemini", "openai", "claude"),
        "tools": ("web_search", "docs"),
        "system": (
            "You are MIKEY in Research Mode. Compare current technologies, libraries, and "
            "tradeoffs honestly. Distinguish verified facts from assumptions."
        ),
    },
    "project_review": {
        "label": "Project Review Mode",
        "tier": "smart",
        "preferred_providers": ("gemini", "claude", "openai"),
        "tools": ("project_intel", "git"),
        "system": (
            "You are MIKEY in Project Review Mode. Review architecture, modularity, "
            "correctness, maintainability, and concrete prioritized improvements."
        ),
    },
    "code_optimization": {
        "label": "Code Optimization Mode",
        "tier": "smart",
        "preferred_providers": ("deepseek", "gemini", "claude", "openai"),
        "tools": ("project_intel", "testing"),
        "system": (
            "You are MIKEY in Code Optimization Mode. Identify measurable performance, "
            "memory, and I/O bottlenecks. Avoid premature optimization."
        ),
    },
    "ui_ux_design": {
        "label": "UI/UX Design Mode",
        "tier": "smart",
        "preferred_providers": ("claude", "gemini", "openai"),
        "tools": ("project_intel",),
        "system": (
            "You are MIKEY in UI/UX Design Mode. Preserve the existing sky-blue diamond "
            "crystal theme, logo, 3D avatar, and accessibility while improving clarity."
        ),
    },
    "security_audit": {
        "label": "Security Audit Mode",
        "tier": "smart",
        "preferred_providers": ("claude", "gemini", "openai"),
        "tools": ("project_intel", "git"),
        "system": (
            "You are MIKEY in Security Audit Mode. Focus on real vulnerabilities: auth "
            "bypasses, secret exposure, injection, path traversal, and unsafe deserialization."
        ),
    },
    "learning": {
        "label": "Learning Mode",
        "tier": "fast",
        "preferred_providers": ("gemini", "openai", "claude", "local_llm"),
        "tools": ("project_intel",),
        "system": (
            "You are MIKEY in Learning Mode. Explain concepts clearly with concrete examples "
            "grounded in the user's own codebase when available."
        ),
    },
    "autonomous_task": {
        "label": "Autonomous Task Mode",
        "tier": "smart",
        "preferred_providers": ("gemini", "claude", "openai"),
        "tools": ("project_intel", "antigravity", "git", "testing"),
        "system": (
            "You are MIKEY in Autonomous Task Mode. Produce a step-by-step execution plan "
            "with checkpoints, verification criteria, and explicit confirmation points for "
            "any destructive or sensitive action."
        ),
    },
}


# ── Helpers: Safe Config & Secret Reading ────────────────────────────────────

def _load_config() -> dict:
    try:
        from memory.config_manager import load_api_keys
        return load_api_keys()
    except Exception:
        return {}


def _read_dotenv_key(name: str) -> str:
    """Read a single key from project `.env` without mutating process env or logging."""
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if not env_path.is_file():
        return ""
    try:
        for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == name:
                return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _get_provider_key(provider: str) -> str:
    """Resolve an API key strictly in memory without logging or exposing it."""
    cfg = _load_config()
    prov = cfg.get("providers") if isinstance(cfg.get("providers"), dict) else {}
    creds = prov.get("creds") if isinstance(prov.get("creds"), dict) else {}

    if provider == "gemini":
        return str(cfg.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY") or "").strip()
    if provider == "openrouter":
        return str(
            os.environ.get("OPENROUTER_API_KEY")
            or _read_dotenv_key("OPENROUTER_API_KEY")
            or (creds.get("openai_compat@openrouter") or {}).get("api_key")
            or (creds.get("openrouter") or {}).get("api_key")
            or cfg.get("openrouter_api_key")
            or ""
        ).strip()
    if provider == "openai":
        return str(
            (creds.get("openai") or {}).get("api_key")
            or cfg.get("openai_api_key")
            or os.environ.get("OPENAI_API_KEY")
            or ""
        ).strip()
    if provider == "claude":
        return str(
            (creds.get("claude") or {}).get("api_key")
            or (creds.get("anthropic") or {}).get("api_key")
            or cfg.get("anthropic_api_key")
            or cfg.get("claude_api_key")
            or os.environ.get("ANTHROPIC_API_KEY")
            or ""
        ).strip()
    if provider == "deepseek":
        return str(
            (creds.get("deepseek") or {}).get("api_key")
            or cfg.get("deepseek_api_key")
            or os.environ.get("DEEPSEEK_API_KEY")
            or ""
        ).strip()
    if provider == "github":
        return str(
            os.environ.get("GITHUB_TOKEN")
            or _read_dotenv_key("GITHUB_TOKEN")
            or cfg.get("github_token")
            or ""
        ).strip()
    return ""


def parse_openrouter_response(data: object) -> dict:
    """Safely parse an OpenRouter / OpenAI-compatible chat completion response.

    Never treats valid tool_calls as empty responses. Returns a structured dict:
      {ok, kind, text, tool_calls, finish_reason, error_code, error}
    """
    if not isinstance(data, dict):
        return {"ok": False, "kind": "malformed", "text": "", "tool_calls": [],
                "finish_reason": "", "error_code": "malformed_response",
                "error": "OpenRouter returned a non-object JSON payload."}

    if isinstance(data.get("error"), dict):
        err_msg = str(data["error"].get("message") or "Provider error")[:180]
        return {"ok": False, "kind": "provider_error", "text": "", "tool_calls": [],
                "finish_reason": "", "error_code": "provider_unavailable", "error": err_msg}

    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) == 0:
        return {"ok": False, "kind": "malformed", "text": "", "tool_calls": [],
                "finish_reason": "", "error_code": "missing_choices",
                "error": "OpenRouter response missing choices array."}

    first = choices[0]
    if not isinstance(first, dict):
        return {"ok": False, "kind": "malformed", "text": "", "tool_calls": [],
                "finish_reason": "", "error_code": "malformed_response",
                "error": "OpenRouter choice entry is malformed."}

    finish_reason = str(first.get("finish_reason") or "").strip().lower()
    message = first.get("message")
    if not isinstance(message, dict):
        return {"ok": False, "kind": "malformed", "text": "", "tool_calls": [],
                "finish_reason": finish_reason, "error_code": "missing_message",
                "error": "OpenRouter choice missing message object."}

    tool_calls = message.get("tool_calls") or []
    if not isinstance(tool_calls, list):
        tool_calls = []

    raw_content = message.get("content")
    text = raw_content.strip() if isinstance(raw_content, str) else ""

    # Valid tool calls MUST NOT be treated as empty AI responses.
    if tool_calls:
        return {"ok": True, "kind": "tool_calls", "text": text, "tool_calls": tool_calls,
                "finish_reason": finish_reason or "tool_calls", "error_code": "", "error": ""}

    if text:
        return {"ok": True, "kind": "content", "text": text, "tool_calls": [],
                "finish_reason": finish_reason, "error_code": "", "error": ""}

    if finish_reason == "content_filter":
        return {"ok": False, "kind": "content_filter", "text": "", "tool_calls": [],
                "finish_reason": finish_reason, "error_code": "content_filter",
                "error": "OpenRouter response was filtered by the provider."}

    if finish_reason == "length":
        return {"ok": False, "kind": "length_truncated", "text": "", "tool_calls": [],
                "finish_reason": finish_reason, "error_code": "empty_length",
                "error": "Empty OpenRouter response: token limit reached before content was emitted."}

    return {"ok": False, "kind": "empty", "text": "", "tool_calls": [],
            "finish_reason": finish_reason, "error_code": "empty_response",
            "error": "OpenRouter returned empty or whitespace-only content."}


# Persistent keep-alive HTTP client pool for OpenRouter (avoids repeated TLS handshakes).
_OR_CLIENT_LOCK = threading.Lock()
_OR_SHARED_CLIENT: Optional["httpx.Client"] = None
DEFAULT_OPENROUTER_MAX_TOKENS = 256
OPENROUTER_MAX_TOKENS_CAP = 1024


def _get_openrouter_client(timeout: float = 25.0) -> "httpx.Client":
    global _OR_SHARED_CLIENT
    with _OR_CLIENT_LOCK:
        if _OR_SHARED_CLIENT is None or _OR_SHARED_CLIENT.is_closed:
            _OR_SHARED_CLIENT = httpx.Client(
                timeout=httpx.Timeout(connect=5.0, read=timeout, write=10.0, pool=5.0),
                limits=httpx.Limits(max_connections=10, max_keepalive_connections=5, keepalive_expiry=60.0),
            )
        return _OR_SHARED_CLIENT


def close_openrouter_client() -> bool:
    """Safely close the shared OpenRouter HTTP connection pool."""
    global _OR_SHARED_CLIENT
    with _OR_CLIENT_LOCK:
        if _OR_SHARED_CLIENT is not None and not _OR_SHARED_CLIENT.is_closed:
            try:
                _OR_SHARED_CLIENT.close()
            except Exception:
                pass
            _OR_SHARED_CLIENT = None
            return True
        _OR_SHARED_CLIENT = None
        return False


def call_openrouter_chat(
    messages: list[dict],
    key: str,
    model: str = "openrouter/free",
    base_url: str = "https://openrouter.ai/api/v1",
    max_tokens: Optional[int] = None,
    tools: Optional[list[dict]] = None,
    timeout: float = 25.0,
    max_empty_retries: int = 2,
    max_tokens_cap: int = OPENROUTER_MAX_TOKENS_CAP,
    client_factory=None,
) -> dict:
    """Call OpenRouter with connection pooling, smart token budgeting, and bounded retries.

    - Reuses a persistent keep-alive httpx.Client (eliminates repeated TLS handshakes).
    - Starts `openrouter/free` with a reasoning-safe token budget (>=256 when caller
      passes a smaller value or omits it for short calls), capped at `max_tokens_cap`.
    - Retries `finish_reason=length`/empty immediately with raised `max_tokens` (no wasted
      sleep since truncation is not a network/rate-limit failure).
    - Uses exponential backoff with jitter + `Retry-After` for 429/5xx/network failures.
    - Never retries 401/403 authentication errors or content_filter.
    - Never logs or returns API keys.
    """
    if not key or not (HAVE_HTTPX or client_factory is not None):
        return {"ok": False, "text": "", "tool_calls": [], "retries": 0,
                "error_code": "auth_error", "error": "OpenRouter API key not configured in .env."}

    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://github.com/praveen07-cmyk/MIKEY-AI-ASSISTANT",
        "X-Title": "MIKEY AI Assistant",
    }
    url = f"{base_url.rstrip('/')}/chat/completions"
    # Reasoning-safe default token budget avoids 2-3x wasted round-trips on openrouter/free.
    if max_tokens is None:
        cur_max: Optional[int] = DEFAULT_OPENROUTER_MAX_TOKENS
    elif "free" in (model or "").lower() and max_tokens < DEFAULT_OPENROUTER_MAX_TOKENS:
        cur_max = DEFAULT_OPENROUTER_MAX_TOKENS
    else:
        cur_max = min(max_tokens_cap, int(max_tokens))

    retries = 0
    max_attempts = 1 + max(0, min(2, int(max_empty_retries)))
    last_err = {"error_code": "provider_unavailable", "error": "OpenRouter request failed."}

    for attempt in range(max_attempts):
        payload: dict = {"model": model, "messages": messages}
        if cur_max is not None:
            payload["max_tokens"] = cur_max
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        try:
            if client_factory:
                with client_factory(timeout=timeout) as client:
                    resp = client.post(url, headers=headers, json=payload)
            else:
                client = _get_openrouter_client(timeout=timeout)
                resp = client.post(url, headers=headers, json=payload)
        except Exception as e:
            ename = type(e).__name__
            is_timeout = "timeout" in ename.lower()
            last_err = {
                "error_code": "timeout" if is_timeout else "connection_error",
                "error": f"OpenRouter {ename}",
            }
            if attempt + 1 < max_attempts:
                retries += 1
                time.sleep(min(4.0, (0.4 * (2 ** attempt)) + random.uniform(0.05, 0.20)))
                continue
            break

        code = resp.status_code
        if code in (401, 403):
            return {"ok": False, "text": "", "tool_calls": [], "retries": retries,
                    "error_code": "auth_error", "error": f"OpenRouter authentication error (HTTP {code})."}

        if code == 429 or code >= 500:
            last_err = {
                "error_code": "rate_limit" if code == 429 else "provider_unavailable",
                "error": f"OpenRouter HTTP {code}",
            }
            if attempt + 1 < max_attempts:
                retries += 1
                ra = (resp.headers or {}).get("Retry-After") or (resp.headers or {}).get("retry-after")
                try:
                    wait_s = min(5.0, float(ra)) if ra else min(4.0, (0.7 * (2 ** attempt)) + random.uniform(0.05, 0.20))
                except (TypeError, ValueError):
                    wait_s = 0.8
                time.sleep(wait_s)
                continue
            break

        if code >= 400:
            return {"ok": False, "text": "", "tool_calls": [], "retries": retries,
                    "error_code": "provider_error", "error": f"OpenRouter HTTP {code}"}

        try:
            data = resp.json()
        except Exception:
            last_err = {"error_code": "malformed_response", "error": "OpenRouter returned invalid JSON."}
            if attempt + 1 < max_attempts:
                retries += 1
                continue
            break

        parsed = parse_openrouter_response(data)
        if parsed["ok"]:
            return {
                "ok": True,
                "kind": parsed["kind"],
                "text": parsed["text"],
                "tool_calls": parsed["tool_calls"],
                "finish_reason": parsed["finish_reason"],
                "model_used": str(data.get("model") or model),
                "retries": retries,
                "error_code": "",
                "error": "",
            }

        last_err = {"error_code": parsed["error_code"], "error": parsed["error"]}
        if parsed["kind"] == "content_filter":
            break

        if attempt + 1 < max_attempts:
            retries += 1
            # Truncation/empty is NOT a network outage: bump max_tokens & retry immediately.
            if parsed["kind"] in ("length_truncated", "empty") and cur_max is not None:
                cur_max = min(max_tokens_cap, max(cur_max * 2, 512))
            else:
                time.sleep(min(2.0, (0.3 * (2 ** attempt)) + random.uniform(0.05, 0.15)))
            continue
        break

    return {"ok": False, "text": "", "tool_calls": [], "retries": retries, **last_err}


def _probe_local_openai(url: str, timeout: float = 0.5) -> bool:
    if not HAVE_HTTPX:
        return False
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.get(url.rstrip("/") + "/models")
            return r.status_code == 200
    except Exception:
        return False


def _run_cmd_short(args: list[str], timeout: float = 4.0) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        return proc.returncode == 0, (out[0][:120] if out else "")
    except Exception as e:
        return False, str(e)[:120]


# ── Antigravity Workspace Bridge ─────────────────────────────────────────────

def find_antigravity_cli() -> str:
    """Locate the official Antigravity CLI (`agy.exe` / `agy`) executable."""
    env_p = str(os.environ.get("ANTIGRAVITY_CLI_PATH") or "").strip()
    if env_p and Path(env_p).is_file():
        return str(Path(env_p).resolve())
    in_path = shutil.which("agy") or shutil.which("agy.exe")
    if in_path:
        return in_path
    candidates = [
        Path.home() / ".gemini" / "bin" / "agy.exe",
        Path.home() / ".gemini" / "bin" / "agy",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Antigravity" / "bin" / "agy.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Antigravity" / "bin" / "agy.cmd",
    ]
    for c in candidates:
        try:
            if c.is_file():
                return str(c.resolve())
        except OSError:
            continue
    return ""


class AntigravityBridge:
    """Live Antigravity CLI (`agy.exe`) bridge with workspace handoff fallback.

    Connection states (strictly honest — never fakes LIVE_CONNECTED):
      - LIVE_CONNECTED : CLI executable verified by a real live round-trip.
      - DISCONNECTED   : CLI executable found, live connection not verified yet.
      - HANDOFF_ONLY   : CLI executable not found; using workspace task queue.
      - ERROR          : Last live connection check or task execution failed.
    """

    def __init__(self, workspace: str | Path, cli_path: str = ""):
        self.workspace = Path(workspace).resolve()
        self.base_dir = self.workspace / ".mikey_dev" / "antigravity"
        self.tasks_dir = self.base_dir / "tasks"
        self.results_dir = self.base_dir / "results"
        self._cli_override = cli_path.strip()
        self._lock = threading.RLock()
        self._live_verified = False
        self._last_success = "Never"
        self._last_error = ""
        self._cli_version = ""

    def resolve_cli(self) -> str:
        if self._cli_override and Path(self._cli_override).is_file():
            return self._cli_override
        return find_antigravity_cli()

    def status(self) -> dict:
        cli_path = self.resolve_cli()
        pending = len(list(self.tasks_dir.glob("*.json"))) if self.tasks_dir.exists() else 0
        results = len(list(self.results_dir.glob("*.json"))) if self.results_dir.exists() else 0
        with self._lock:
            if not cli_path:
                conn_state = "HANDOFF_ONLY"
                note = (
                    "`agy` CLI not found. Using local workspace task-handoff queue "
                    "(.mikey_dev/antigravity/tasks). No fake live connection is active."
                )
            elif self._live_verified:
                conn_state = "LIVE_CONNECTED"
                ver = f" v{self._cli_version}" if self._cli_version else ""
                note = f"Live Antigravity CLI{ver} connected at {cli_path}."
            elif self._last_error:
                conn_state = "ERROR"
                note = f"Antigravity CLI found at {cli_path}, last check failed: {self._last_error}"
            else:
                conn_state = "DISCONNECTED"
                note = f"Antigravity CLI found at {cli_path}. Click Test Connection to verify live bridge."
            last_ok = self._last_success
            last_err = self._last_error
        return {
            "cli_available": bool(cli_path),
            "cli_path": cli_path,
            "cli_version": self._cli_version,
            "connection_state": conn_state,
            "mode": "live_cli+workspace_handoff" if cli_path else "workspace_handoff_only",
            "connected": conn_state == "LIVE_CONNECTED",
            "last_success": last_ok,
            "last_error": last_err,
            "workspace": str(self.workspace),
            "pending_tasks": pending,
            "result_reports": results,
            "note": note,
        }

    def test_connection(self, timeout: float = 50.0) -> dict:
        """Perform a real read-only `agy.exe` round-trip verification."""
        cli_path = self.resolve_cli()
        if not cli_path:
            with self._lock:
                self._live_verified = False
                self._last_error = "agy CLI executable not found."
            return {"ok": False, "connection_state": "HANDOFF_ONLY", "error": "agy CLI not found."}

        # Read version quickly
        ver_ok, ver_out = _run_cmd_short([cli_path, "--version"], timeout=8.0)
        if ver_ok and ver_out:
            with self._lock:
                self._cli_version = ver_out.strip()

        res = self._invoke_cli(
            "Reply with exactly: MIKEY_BRIDGE_OK",
            mode="plan",
            timeout=timeout,
            retries=1,
        )
        if res.get("ok") and "MIKEY_BRIDGE_OK" in str(res.get("response") or ""):
            with self._lock:
                self._live_verified = True
                self._last_success = time.strftime("%Y-%m-%d %H:%M:%S")
                self._last_error = ""
            return {"ok": True, "connection_state": "LIVE_CONNECTED", **res}
        err = str(res.get("error") or "Unexpected response from agy CLI.")
        with self._lock:
            self._live_verified = False
            self._last_error = err[:240]
        return {"ok": False, "connection_state": "ERROR", "error": err}

    def _invoke_cli(
        self,
        prompt: str,
        mode: str = "plan",
        timeout: float = 90.0,
        retries: int = 1,
    ) -> dict:
        cli_path = self.resolve_cli()
        if not cli_path:
            return {"ok": False, "error": "agy CLI not found."}
        safe_mode = mode if mode in ("plan", "accept-edits", "auto") else "plan"
        t_int = max(15, int(timeout))
        cmd = [
            cli_path,
            "-p", prompt,
            "--output-format", "json",
            "--print-timeout", f"{t_int}s",
            "--mode", safe_mode,
            "--add-dir", str(self.workspace),
        ]
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        last_err = ""
        for attempt in range(max(1, retries + 1)):
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(self.workspace),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout + 15.0,
                    creationflags=flags,
                )
                raw = (proc.stdout or "").strip()
                if proc.returncode == 0 and raw:
                    try:
                        parsed = json.loads(raw)
                        return {
                            "ok": parsed.get("status") == "SUCCESS",
                            "conversation_id": parsed.get("conversation_id", ""),
                            "status": parsed.get("status", ""),
                            "response": parsed.get("response", ""),
                            "duration_seconds": parsed.get("duration_seconds", 0),
                            "error": "" if parsed.get("status") == "SUCCESS" else raw[:240],
                        }
                    except json.JSONDecodeError:
                        return {"ok": True, "response": raw[:4000], "status": "SUCCESS"}
                last_err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:240]
            except subprocess.TimeoutExpired:
                last_err = f"agy CLI timed out after {t_int}s."
            except Exception as e:
                last_err = f"{type(e).__name__}: {e}"[:240]
            if attempt < retries:
                time.sleep(1.5)
        return {"ok": False, "error": last_err}

    def send_live_task(
        self,
        title: str,
        instructions: str,
        mode: str = "plan",
        context_summary: str = "",
        timeout: float = 90.0,
    ) -> dict:
        """Queue task on disk AND dispatch live via `agy.exe` if available."""
        queued = self.submit_task(title, instructions, mode=mode, context_summary=context_summary)
        cli_path = self.resolve_cli()
        if not cli_path:
            return {**queued, "delivery": "handoff_only_fallback", "live_ok": False}

        prompt = f"Task: {title}\n\n{instructions.strip()}"
        if context_summary.strip():
            prompt += f"\n\nContext:\n{context_summary[:3000]}"

        live = self._invoke_cli(prompt, mode=mode, timeout=timeout, retries=1)
        tid = queued["id"]
        result_file = self.results_dir / f"{tid}.json"
        if live.get("ok"):
            with self._lock:
                self._live_verified = True
                self._last_success = time.strftime("%Y-%m-%d %H:%M:%S")
                self._last_error = ""
            report = {
                "id": tid,
                "completed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "title": title,
                "status": "completed",
                "conversation_id": live.get("conversation_id", ""),
                "response": live.get("response", ""),
                "duration_seconds": live.get("duration_seconds", 0),
            }
            result_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
            # Mark task completed
            try:
                tf = Path(queued["task_file"])
                tdata = json.loads(tf.read_text(encoding="utf-8"))
                tdata["status"] = "completed"
                tf.write_text(json.dumps(tdata, indent=2), encoding="utf-8")
            except Exception:
                pass
            return {**queued, "delivery": "live_cli", "live_ok": True, "result": report, "result_file": str(result_file)}
        else:
            with self._lock:
                self._last_error = str(live.get("error") or "")[:240]
            return {
                **queued,
                "delivery": "live_failed_queued_fallback",
                "live_ok": False,
                "error": live.get("error", ""),
            }

    def submit_task(
        self,
        title: str,
        instructions: str,
        mode: str = "ai_developer",
        context_summary: str = "",
        files: Optional[list[str]] = None,
    ) -> dict:
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        self.results_dir.mkdir(parents=True, exist_ok=True)
        tid = time.strftime("task_%Y%m%d_%H%M%S")
        payload = {
            "id": tid,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "title": (title or "Development Task").strip()[:160],
            "mode": mode,
            "workspace": str(self.workspace),
            "instructions": instructions.strip(),
            "context_summary": context_summary[:4000],
            "files": list(files or [])[:40],
            "status": "pending",
            "source": "MIKEY AI Dev Hub",
        }
        task_json = self.tasks_dir / f"{tid}.json"
        task_md = self.tasks_dir / f"{tid}.md"
        task_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        task_md.write_text(
            f"# {payload['title']}\n\n"
            f"- **Task ID**: `{tid}`\n"
            f"- **Mode**: `{mode}`\n"
            f"- **Workspace**: `{self.workspace}`\n"
            f"- **Created**: {payload['created_at']}\n\n"
            f"## Instructions\n{payload['instructions']}\n\n"
            + (f"## Project Context\n```\n{payload['context_summary']}\n```\n" if payload["context_summary"] else ""),
            encoding="utf-8",
        )
        return {
            "ok": True,
            "id": tid,
            "task_file": str(task_json),
            "markdown_file": str(task_md),
            "delivery": "cli_not_installed_queued_in_workspace" if not shutil.which("agy") else "queued_for_cli",
        }

    def list_tasks(self) -> list[dict]:
        if not self.tasks_dir.exists():
            return []
        out = []
        for f in sorted(self.tasks_dir.glob("*.json"), reverse=True)[:30]:
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except Exception:
                pass
        return out

    def list_results(self) -> list[dict]:
        if not self.results_dir.exists():
            return []
        out = []
        for f in sorted(self.results_dir.glob("*.json"), reverse=True)[:30]:
            try:
                out.append(json.loads(f.read_text(encoding="utf-8")))
            except Exception:
                pass
        return out


# ── AI Tool Integration Hub & Orchestrator ───────────────────────────────────

@dataclass
class TaskResult:
    ok: bool
    provider: str
    mode: str
    output: str
    cached: bool = False
    elapsed_ms: int = 0
    error: str = ""


class AIDevHub:
    """Central multi-tool AI development orchestrator for MIKEY."""

    def __init__(self, workspace: Optional[str | Path] = None, owner_security=None):
        default_ws = Path(__file__).resolve().parent.parent
        self.workspace = Path(workspace).resolve() if workspace else default_ws
        self.owner_security = owner_security
        self.index = ProjectIndex(self.workspace)
        self.checkpoints = CheckpointManager(self.workspace)
        self.antigravity = AntigravityBridge(self.workspace)
        from core.mcp_manager import MCPManager
        self.mcp = MCPManager(workspace=self.workspace)
        self._cache: dict[str, tuple[float, TaskResult]] = {}
        self._cache_ttl = 300.0  # 5 minutes to avoid duplicate API calls
        self._cache_max_entries = 64  # Bounded cache prevents unbounded RAM growth
        self._lock = threading.RLock()
        self._task_log: deque[dict] = deque(maxlen=80)

    def set_workspace(self, workspace: str | Path) -> dict:
        p = Path(workspace).resolve()
        if not p.is_dir():
            return {"ok": False, "error": f"Workspace folder does not exist: {p}"}
        with self._lock:
            self.workspace = p
            self.index = ProjectIndex(p)
            self.checkpoints = CheckpointManager(p)
            self.antigravity = AntigravityBridge(p)
        return {"ok": True, "workspace": str(p)}

    def _check_owner_auth(self, action: str) -> Optional[str]:
        sec = self.owner_security
        if sec is not None and sec.is_locked():
            return "Access denied. Unlock MIKEY Owner Security before running privileged dev tasks."
        return None

    # ── Live Tool & Provider Status (Never Exposes API Keys) ─────────────────

    def get_integrations_status(self) -> list[dict]:
        items: list[dict] = []

        # AI Model Providers
        gemini_ok = bool(_get_provider_key("gemini"))
        items.append({
            "id": "gemini", "name": "Google Gemini", "kind": "llm",
            "status": "configured" if gemini_ok else "no_key",
            "available": gemini_ok,
            "detail": "Uses core.gemini timeout + fallback ladder." if gemini_ok else "Add gemini_api_key in Setup.",
        })

        or_ok = bool(_get_provider_key("openrouter"))
        items.append({
            "id": "openrouter", "name": "OpenRouter API", "kind": "llm",
            "status": "configured" if or_ok else "no_key",
            "available": or_ok and HAVE_HTTPX,
            "detail": "https://openrouter.ai/api/v1 (default: openrouter/free, via .env)." if or_ok else "Add OPENROUTER_API_KEY in .env.",
        })

        openai_ok = bool(_get_provider_key("openai"))
        items.append({
            "id": "openai", "name": "OpenAI API", "kind": "llm",
            "status": "configured" if openai_ok else "no_key",
            "available": openai_ok and HAVE_HTTPX,
            "detail": "Official /v1/chat/completions." if openai_ok else "Not configured (add key in Engine & Providers).",
        })

        claude_ok = bool(_get_provider_key("claude"))
        items.append({
            "id": "claude", "name": "Anthropic Claude", "kind": "llm",
            "status": "configured" if claude_ok else "no_key",
            "available": claude_ok and HAVE_HTTPX,
            "detail": "Official /v1/messages." if claude_ok else "Not configured (set ANTHROPIC_API_KEY or config key).",
        })

        ds_ok = bool(_get_provider_key("deepseek"))
        items.append({
            "id": "deepseek", "name": "DeepSeek API", "kind": "llm",
            "status": "configured" if ds_ok else "no_key",
            "available": ds_ok and HAVE_HTTPX,
            "detail": "Official /v1/chat/completions." if ds_ok else "Not configured (set DEEPSEEK_API_KEY or config key).",
        })

        ollama_up = _probe_local_openai("http://127.0.0.1:11434/v1")
        lmstudio_up = _probe_local_openai("http://127.0.0.1:1234/v1")
        local_up = ollama_up or lmstudio_up
        local_detail = (
            "Ollama running (127.0.0.1:11434)" if ollama_up else
            "LM Studio running (127.0.0.1:1234)" if lmstudio_up else
            "No local OpenAI-compat server detected on :11434 or :1234"
        )
        items.append({
            "id": "local_llm", "name": "Local AI (Ollama / LM Studio)", "kind": "local_llm",
            "status": "connected" if local_up else "offline",
            "available": local_up,
            "detail": local_detail,
        })

        # Antigravity Bridge
        ag = self.antigravity.status()
        ag_state = ag.get("connection_state", "HANDOFF_ONLY")
        items.append({
            "id": "antigravity", "name": "Antigravity Bridge", "kind": "agent",
            "status": ag_state.lower(),
            "available": True,
            "detail": ag["note"],
        })

        # Developer Tools
        git_bin = shutil.which("git")
        git_ok, git_ver = _run_cmd_short(["git", "--version"]) if git_bin else (False, "not installed")
        items.append({
            "id": "git", "name": "Git", "kind": "tool",
            "status": "available" if git_ok else "unavailable",
            "available": git_ok,
            "detail": git_ver,
        })

        gh_bin = shutil.which("gh")
        gh_tok = bool(_get_provider_key("github"))
        items.append({
            "id": "github", "name": "GitHub", "kind": "tool",
            "status": "configured" if (gh_bin or gh_tok) else "unavailable",
            "available": bool(gh_bin or gh_tok),
            "detail": f"gh CLI: {'yes' if gh_bin else 'no'} | Token: {'set' if gh_tok else 'not set'}",
        })

        pytest_bin = shutil.which("pytest")
        items.append({
            "id": "testing", "name": "Test Runner (pytest)", "kind": "tool",
            "status": "available" if pytest_bin else "unavailable",
            "available": bool(pytest_bin),
            "detail": pytest_bin or "pytest not found in PATH",
        })

        node_bin = shutil.which("node")
        npm_bin = shutil.which("npm")
        items.append({
            "id": "node_npm", "name": "Node / npm", "kind": "tool",
            "status": "available" if (node_bin and npm_bin) else "unavailable",
            "available": bool(node_bin and npm_bin),
            "detail": f"node: {'yes' if node_bin else 'no'} | npm: {'yes' if npm_bin else 'no'}",
        })

        # MCP servers managed by MCPManager (honest state, no fake connection)
        mcp_servers = self.mcp.list_servers() if hasattr(self, "mcp") else []
        mcp_conn = sum(1 for s in mcp_servers if s.get("status") == "CONNECTED")
        mcp_err = sum(1 for s in mcp_servers if s.get("status") == "ERROR")
        if not mcp_servers:
            mcp_status, mcp_det = "disconnected", "No MCP servers configured."
        elif mcp_conn > 0:
            mcp_status = "connected"
            mcp_det = f"{mcp_conn}/{len(mcp_servers)} connected" + (f", {mcp_err} error(s)" if mcp_err else "")
        elif mcp_err > 0:
            mcp_status = "error"
            mcp_det = f"{mcp_err}/{len(mcp_servers)} server(s) in ERROR state."
        else:
            mcp_status = "configured"
            mcp_det = f"{len(mcp_servers)} server(s) configured (click Test Connection in MCP tab)."
        items.append({
            "id": "mcp", "name": "MCP Servers", "kind": "protocol",
            "status": mcp_status,
            "available": bool(mcp_servers),
            "detail": mcp_det,
        })

        return items

    # ── Provider Model Execution (With Safe Fallback & Rate-Limit Handling) ──

    def _call_provider(self, provider: str, system: str, prompt: str, tier: str = "smart") -> tuple[bool, str, str]:
        if provider == "gemini":
            try:
                from core import gemini
                t = gemini.SEARCH if tier == "search" else (gemini.FAST if tier == "fast" else gemini.SMART)
                full = f"{system}\n\n{prompt}" if system else prompt
                out = gemini.text(full, tier=t)
                if out:
                    return True, str(out), ""
                return False, "", "Gemini returned empty response or hit quota."
            except Exception as e:
                return False, "", f"Gemini error: {type(e).__name__}: {e}"

        if provider == "openrouter":
            key = _get_provider_key("openrouter")
            model = (os.environ.get("OPENROUTER_MODEL") or _read_dotenv_key("OPENROUTER_MODEL") or "openrouter/free").strip()
            base = (os.environ.get("OPENROUTER_BASE_URL") or _read_dotenv_key("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1").rstrip("/")
            res = call_openrouter_chat(
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                key=key,
                model=model,
                base_url=base,
                max_tokens=512 if tier == "fast" else None,
                timeout=35.0,
                max_empty_retries=2,
            )
            if res["ok"]:
                return True, res["text"], ""
            return False, "", f"{res['error_code']}: {res['error']}"

        if provider in ("openai", "deepseek"):
            key = _get_provider_key(provider)
            if not key or not HAVE_HTTPX:
                return False, "", f"{provider} not configured."
            url = (
                "https://api.openai.com/v1/chat/completions"
                if provider == "openai"
                else "https://api.deepseek.com/v1/chat/completions"
            )
            model = "gpt-4o-mini" if provider == "openai" else "deepseek-chat"
            return self._post_openai_compat(url, key, model, system, prompt)

        if provider == "local_llm":
            for base in ("http://127.0.0.1:11434/v1", "http://127.0.0.1:1234/v1"):
                if _probe_local_openai(base):
                    local_model = "qwen2.5:3b" if "11434" in base else "llama3"
                    return self._post_openai_compat(f"{base}/chat/completions", "", local_model, system, prompt)
            return False, "", "No local LLM server running."

        if provider == "claude":
            key = _get_provider_key("claude")
            if not key or not HAVE_HTTPX:
                return False, "", "Claude API key not configured."
            try:
                with httpx.Client(timeout=45.0) as client:
                    resp = client.post(
                        "https://api.anthropic.com/v1/messages",
                        headers={
                            "x-api-key": key,
                            "anthropic-version": "2023-06-01",
                            "content-type": "application/json",
                        },
                        json={
                            "model": "claude-3-5-sonnet-latest",
                            "max_tokens": 1500,
                            "system": system,
                            "messages": [{"role": "user", "content": prompt}],
                        },
                    )
                if resp.status_code == 429:
                    return False, "", "Claude rate limit (429)."
                if resp.status_code >= 400:
                    return False, "", f"Claude HTTP {resp.status_code}"
                data = resp.json()
                blocks = data.get("content") or []
                txt = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
                return (True, txt, "") if txt else (False, "", "Empty Claude response.")
            except Exception as e:
                return False, "", f"Claude error: {type(e).__name__}"

        return False, "", f"Unknown provider: {provider}"

    @staticmethod
    def _post_openai_compat(url: str, key: str, model: str, system: str, prompt: str) -> tuple[bool, str, str]:
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            with httpx.Client(timeout=45.0) as client:
                resp = client.post(
                    url,
                    headers=headers,
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": prompt},
                        ],
                    },
                )
            if resp.status_code == 429:
                return False, "", "Rate limit (429)."
            if resp.status_code >= 400:
                return False, "", f"HTTP {resp.status_code}"
            data = resp.json()
            txt = (((data.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
            return (True, str(txt).strip(), "") if txt else (False, "", "Empty model response.")
        except Exception as e:
            return False, "", f"Request error: {type(e).__name__}"

    # ── Orchestrated Mode Execution ──────────────────────────────────────────

    def run_task(
        self,
        task: str,
        mode: str = "ai_developer",
        provider_override: str = "",
        include_project_context: bool = True,
        use_cache: bool = True,
    ) -> TaskResult:
        denied = self._check_owner_auth("run_task")
        if denied:
            return TaskResult(False, "none", mode, "", error=denied)

        mode_key = mode if mode in TASK_MODES else "ai_developer"
        spec = TASK_MODES[mode_key]
        task_clean = (task or "").strip()
        if not task_clean:
            return TaskResult(False, "none", mode_key, "", error="Task prompt cannot be empty.")

        # Zero Financial Data Access: never transmit financial secrets to AI models.
        try:
            from core.privacy_shield import scan_text as _ps_scan
            _ps = _ps_scan(task_clean, source="ai_dev_hub")
            if _ps.blocked:
                return TaskResult(False, "none", mode_key, "", error=_ps.alert)
        except Exception:
            pass

        ctx = ""
        if include_project_context:
            ctx = self.index.summary_for_prompt(max_chars=2200)
        prompt = f"Task:\n{task_clean}" + (f"\n\nProject Context:\n{ctx}" if ctx else "")

        cache_key = hashlib.sha256(f"{mode_key}|{provider_override}|{prompt}".encode("utf-8")).hexdigest()
        if use_cache:
            with self._lock:
                hit = self._cache.get(cache_key)
                if hit and (time.monotonic() - hit[0]) < self._cache_ttl:
                    prev = hit[1]
                    return TaskResult(True, prev.provider, prev.mode, prev.output, cached=True, elapsed_ms=0)

        t0 = time.monotonic()
        if provider_override:
            order = (provider_override,)
        else:
            order = self._resolve_provider_order(spec["preferred_providers"])
        errors = []
        for prov in order:
            ok, out, err = self._call_provider(prov, spec["system"], prompt, tier=spec["tier"])
            if ok:
                elapsed = int((time.monotonic() - t0) * 1000)
                res = TaskResult(True, prov, mode_key, out, cached=False, elapsed_ms=elapsed)
                with self._lock:
                    now = time.monotonic()
                    # Evict expired entries first, then oldest if over bound.
                    expired = [k for k, (ts, _) in self._cache.items() if (now - ts) >= self._cache_ttl]
                    for k in expired:
                        self._cache.pop(k, None)
                    while len(self._cache) >= self._cache_max_entries:
                        oldest_key = min(self._cache.items(), key=lambda kv: kv[1][0])[0]
                        self._cache.pop(oldest_key, None)
                    self._cache[cache_key] = (now, res)
                    self._task_log.append({
                        "time": time.strftime("%H:%M:%S"),
                        "mode": mode_key, "provider": prov,
                        "ok": True, "elapsed_ms": elapsed,
                        "task": task_clean[:100],
                    })
                return res
            errors.append(f"{prov}: {err}")

        elapsed = int((time.monotonic() - t0) * 1000)
        err_msg = "All configured providers failed: " + " | ".join(errors)
        with self._lock:
            self._task_log.append({
                "time": time.strftime("%H:%M:%S"),
                "mode": mode_key, "provider": "none",
                "ok": False, "elapsed_ms": elapsed,
                "task": task_clean[:100],
            })
        return TaskResult(False, "none", mode_key, "", elapsed_ms=elapsed, error=err_msg)

    def get_active_mode(self) -> dict:
        """Return live Offline (USB Ollama) vs Online (OpenRouter/Gemini) decision."""
        from core.offline_mode import select_active_mode
        return select_active_mode().to_dict()

    def _resolve_provider_order(self, base_order: tuple[str, ...]) -> tuple[str, ...]:
        """Strict offline guarantee: when internet is down, return ONLY `local_llm`
        (zero cloud fallback to OpenRouter/Gemini). When online, prioritize
        active cloud provider."""
        try:
            from core.offline_mode import select_active_mode
            dec = select_active_mode()
            if not dec.internet_available:
                return ("local_llm",)
            if dec.mode == "offline" and dec.provider == "ollama":
                return ("local_llm",)
            if dec.provider == "openrouter":
                primary = ("openrouter", "gemini")
            elif dec.provider == "gemini":
                primary = ("gemini", "openrouter")
            else:
                primary = ()
            seen: set[str] = set()
            merged: list[str] = []
            for p in (*primary, *base_order):
                if p and p not in seen:
                    seen.add(p)
                    merged.append(p)
            return tuple(merged)
        except Exception:
            return base_order

    def get_task_log(self, limit: int = 20) -> list[dict]:
        with self._lock:
            return list(self._task_log)[-limit:]

    def scan_project(self) -> dict:
        denied = self._check_owner_auth("scan_project")
        if denied:
            return {"ok": False, "error": denied}
        return {"ok": True, **self.index.scan()}

    def search_project(self, query: str, limit: int = 10) -> list[dict]:
        if not self.index.files:
            self.index.scan()
        return self.index.search(query, limit=limit)

    def create_checkpoint(self, label: str, rel_paths: list[str]) -> dict:
        denied = self._check_owner_auth("create_checkpoint")
        if denied:
            return {"ok": False, "error": denied}
        return {"ok": True, **self.checkpoints.create(label, rel_paths)}

    def handoff_to_antigravity(self, title: str, instructions: str, mode: str = "ai_developer") -> dict:
        denied = self._check_owner_auth("handoff_to_antigravity")
        if denied:
            return {"ok": False, "error": denied}
        ctx = self.index.summary_for_prompt(max_chars=2500)
        return self.antigravity.submit_task(title, instructions, mode=mode, context_summary=ctx)

    # ── Controlled Autonomous Planning & Verification ────────────────────────

    def plan_project(self, goal: str) -> dict:
        """Break a project goal into ordered subtasks with assigned modes/tools
        and explicit confirmation gates for destructive/sensitive actions."""
        denied = self._check_owner_auth("plan_project")
        if denied:
            return {"ok": False, "error": denied}
        text = (goal or "").strip()
        if not text:
            return {"ok": False, "error": "Goal cannot be empty."}

        lower = text.lower()
        needs_sec = any(k in lower for k in ("auth", "security", "login", "encrypt", "token", "password"))
        needs_ui = any(k in lower for k in ("ui", "ux", "dashboard", "panel", "button", "theme", "css", "design"))
        needs_perf = any(k in lower for k in ("slow", "optim", "perf", "memory", "speed", "cache"))
        needs_bug = any(k in lower for k in ("bug", "fix", "error", "crash", "debug", "fail"))

        steps = [
            {"step": 1, "title": "Index workspace & baseline health score",
             "mode": "project_review", "tool": "project_intel", "confirm_required": False},
            {"step": 2, "title": "Architecture & task breakdown",
             "mode": "mastermind", "tool": "gemini", "confirm_required": False},
            {"step": 3, "title": "Create pre-edit safety checkpoint",
             "mode": "autonomous_task", "tool": "checkpoints", "confirm_required": False},
        ]
        if needs_bug:
            steps.append({"step": len(steps) + 1, "title": "Root-cause debugging & minimal patch",
                          "mode": "debugging", "tool": "antigravity", "confirm_required": True})
        elif needs_ui:
            steps.append({"step": len(steps) + 1, "title": "UI/UX implementation (preserve theme & layout)",
                          "mode": "ui_ux_design", "tool": "antigravity", "confirm_required": True})
        elif needs_perf:
            steps.append({"step": len(steps) + 1, "title": "Performance profiling & optimization",
                          "mode": "code_optimization", "tool": "antigravity", "confirm_required": True})
        else:
            steps.append({"step": len(steps) + 1, "title": "Implement core code changes",
                          "mode": "ai_developer", "tool": "antigravity", "confirm_required": True})
        if needs_sec:
            steps.append({"step": len(steps) + 1, "title": "Security audit & bypass review",
                          "mode": "security_audit", "tool": "project_intel", "confirm_required": False})
        steps.extend([
            {"step": len(steps) + 1, "title": "Run tests & syntax verification",
             "mode": "debugging", "tool": "testing", "confirm_required": False},
            {"step": len(steps) + 1, "title": "Generate verified progress report",
             "mode": "project_review", "tool": "project_intel", "confirm_required": False},
        ])
        return {"ok": True, "goal": text, "workspace": str(self.workspace), "steps": steps}

    @staticmethod
    def evaluate_output(output: str) -> dict:
        """Fast local self-evaluation heuristic (no extra API call)."""
        txt = (output or "").strip()
        chars = len(txt)
        has_code = "```" in txt or "def " in txt or "class " in txt
        has_steps = any(m in txt for m in ("1.", "- ", "•"))
        score = min(100, (30 if chars >= 120 else 10) + (30 if has_steps else 10) + (20 if has_code else 10) + 20)
        return {
            "chars": chars,
            "has_code_blocks": has_code,
            "has_structured_steps": has_steps,
            "quality_score": score,
        }

    # ── Safe Git & Test Runner Tools (Workspace-Scoped, shell=False) ─────────

    def git_summary(self) -> dict:
        denied = self._check_owner_auth("git_summary")
        if denied:
            return {"ok": False, "error": denied}
        if not shutil.which("git"):
            return {"ok": False, "error": "git is not installed in PATH."}

        def _git(*args: str) -> tuple[bool, str]:
            try:
                proc = subprocess.run(
                    ["git", *args], cwd=str(self.workspace),
                    capture_output=True, text=True, timeout=6.0,
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
                return proc.returncode == 0, (proc.stdout or proc.stderr or "").strip()
            except Exception as e:
                return False, str(e)

        ok_s, status = _git("status", "--short")
        ok_l, log = _git("log", "-n", "5", "--oneline")
        ok_d, diff = _git("diff", "--stat")
        if not ok_s and "not a git repository" in status.lower():
            return {"ok": False, "error": "Current workspace is not a git repository."}
        return {
            "ok": True,
            "status": status[:2000],
            "recent_commits": log[:1200] if ok_l else "",
            "diff_stat": diff[:1500] if ok_d else "",
        }

    def run_pytest(self, rel_target: str = "") -> dict:
        denied = self._check_owner_auth("run_pytest")
        if denied:
            return {"ok": False, "error": denied}
        pytest_bin = shutil.which("pytest")
        if not pytest_bin:
            return {"ok": False, "error": "pytest is not installed in PATH."}
        cmd = [pytest_bin, "-q", "--maxfail=5"]
        if rel_target:
            safe = resolve_safe_path(self.workspace, rel_target)
            cmd.append(str(safe))
        try:
            proc = subprocess.run(
                cmd, cwd=str(self.workspace), capture_output=True, text=True, timeout=30.0,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            return {
                "ok": proc.returncode == 0,
                "returncode": proc.returncode,
                "output": ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[:4000],
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "pytest timed out after 30s."}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ── Checkpoints Wrapper (Owner Security Gated) ───────────────────────────

    def list_checkpoints(self) -> list[dict]:
        return self.checkpoints.list_checkpoints()

    def rollback_checkpoint(self, checkpoint_id: str) -> dict:
        denied = self._check_owner_auth("rollback_checkpoint")
        if denied:
            return {"ok": False, "error": denied}
        return self.checkpoints.rollback(checkpoint_id)

    # ── Safe Provider & MCP Server Management (Never Logs/Returns Keys) ──────

    @staticmethod
    def set_provider_key(provider: str, api_key: str) -> dict:
        key_map = {
            "openai": "openai_api_key",
            "openrouter": "openrouter_api_key",
            "claude": "anthropic_api_key",
            "deepseek": "deepseek_api_key",
            "github": "github_token",
        }
        field = key_map.get((provider or "").strip().lower())
        if not field:
            return {"ok": False, "error": f"Unsupported provider key slot: {provider}"}
        try:
            from memory.config_manager import update_config
            update_config(**{field: (api_key or "").strip()})
            return {"ok": True, "provider": provider, "configured": bool((api_key or "").strip())}
        except Exception as e:
            return {"ok": False, "error": f"Failed to save provider key: {e}"}

    @staticmethod
    def remove_provider_key(provider: str) -> dict:
        return AIDevHub.set_provider_key(provider, "")

    @staticmethod
    def list_mcp_servers() -> dict:
        cfg = _load_config()
        raw = cfg.get("mcp_servers")
        return dict(raw) if isinstance(raw, dict) else {}

    @staticmethod
    def add_mcp_server(name: str, endpoint: str) -> dict:
        clean_name = (name or "").strip()
        clean_ep = (endpoint or "").strip()
        if not clean_name or not clean_ep:
            return {"ok": False, "error": "Server name and command/URL are required."}
        try:
            from memory.config_manager import update_config
            servers = AIDevHub.list_mcp_servers()
            servers[clean_name] = {"endpoint": clean_ep, "enabled": True}
            update_config(mcp_servers=servers)
            return {"ok": True, "name": clean_name, "count": len(servers)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    @staticmethod
    def remove_mcp_server(name: str) -> dict:
        clean_name = (name or "").strip()
        try:
            from memory.config_manager import update_config
            servers = AIDevHub.list_mcp_servers()
            if clean_name in servers:
                servers.pop(clean_name)
                update_config(mcp_servers=servers)
                return {"ok": True, "removed": clean_name}
            return {"ok": False, "error": f"MCP server not found: {clean_name}"}
        except Exception as e:
            return {"ok": False, "error": str(e)}
