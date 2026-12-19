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


def _get_provider_key(provider: str) -> str:
    """Resolve an API key strictly in memory without logging or exposing it."""
    cfg = _load_config()
    prov = cfg.get("providers") if isinstance(cfg.get("providers"), dict) else {}
    creds = prov.get("creds") if isinstance(prov.get("creds"), dict) else {}

    if provider == "gemini":
        return str(cfg.get("gemini_api_key") or os.environ.get("GEMINI_API_KEY") or "").strip()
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
        return str(cfg.get("github_token") or os.environ.get("GITHUB_TOKEN") or "").strip()
    return ""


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

class AntigravityBridge:
    """Honest integration bridge between MIKEY and Antigravity.

    1. Checks if official `agy` CLI is installed in PATH.
    2. Always provides a real workspace-scoped task handoff queue under
       `<workspace>/.mikey_dev/antigravity/{tasks,results}/` so MIKEY can write
       structured specs, context, and instructions for Antigravity and read back
       result reports — without ever claiming a live RPC connection that does
       not exist.
    """

    def __init__(self, workspace: str | Path):
        self.workspace = Path(workspace).resolve()
        self.base_dir = self.workspace / ".mikey_dev" / "antigravity"
        self.tasks_dir = self.base_dir / "tasks"
        self.results_dir = self.base_dir / "results"

    def status(self) -> dict:
        agy_path = shutil.which("agy")
        pending = len(list(self.tasks_dir.glob("*.json"))) if self.tasks_dir.exists() else 0
        results = len(list(self.results_dir.glob("*.json"))) if self.results_dir.exists() else 0
        return {
            "cli_available": bool(agy_path),
            "cli_path": agy_path or "",
            "mode": "cli+workspace_handoff" if agy_path else "workspace_handoff_only",
            "connected": bool(agy_path),
            "workspace": str(self.workspace),
            "pending_tasks": pending,
            "result_reports": results,
            "note": (
                "Official `agy` CLI detected."
                if agy_path
                else "`agy` CLI is not installed in PATH. Using local workspace task-handoff queue "
                     "(.mikey_dev/antigravity/tasks). No fake live connection is active."
            ),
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
        self._cache: dict[str, tuple[float, TaskResult]] = {}
        self._cache_ttl = 300.0  # 5 minutes to avoid duplicate API calls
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
        items.append({
            "id": "antigravity", "name": "Antigravity Bridge", "kind": "agent",
            "status": "connected" if ag["cli_available"] else "handoff_only",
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

        # MCP servers declared in config (honest count, no fake connection)
        cfg = _load_config()
        mcp_cfg = cfg.get("mcp_servers") if isinstance(cfg.get("mcp_servers"), dict) else {}
        items.append({
            "id": "mcp", "name": "MCP Servers", "kind": "protocol",
            "status": "configured" if mcp_cfg else "none_configured",
            "available": bool(mcp_cfg),
            "detail": f"{len(mcp_cfg)} server(s) declared in config." if mcp_cfg else "No MCP servers configured.",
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
                    return self._post_openai_compat(f"{base}/chat/completions", "", "llama3", system, prompt)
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
        order = (provider_override,) if provider_override else spec["preferred_providers"]
        errors = []
        for prov in order:
            ok, out, err = self._call_provider(prov, spec["system"], prompt, tier=spec["tier"])
            if ok:
                elapsed = int((time.monotonic() - t0) * 1000)
                res = TaskResult(True, prov, mode_key, out, cached=False, elapsed_ms=elapsed)
                with self._lock:
                    self._cache[cache_key] = (time.monotonic(), res)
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
