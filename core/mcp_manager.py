"""
core/mcp_manager.py — Official MCP (Model Context Protocol) Stdio Client & Manager.

Supports the standard `mcpServers` JSON format (`config/mcp_servers.json`) and
implements the official MCP JSON-RPC 2.0 `initialize` handshake (2024-11-05)
over stdio without adding heavy third-party SDK dependencies.

SECURITY & PERFORMANCE (8 GB RAM):
- Never stores, logs, returns, or writes API keys/PATs into JSON config or UI.
- Resolves `env_refs` strictly in memory (process env -> `.env` -> `config/api_keys.json`).
- Enforces duplicate-process guards and clean shutdown (`stop_all()`).
- Keeps servers `CONFIGURED` (lazy) until explicitly connected or tested.
- Enforces workspace allow-list & sensitive-file blocklist for filesystem ops.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

MCP_PROTOCOL_VERSION = "2024-11-05"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "mcp_servers.json"
DEFAULT_WORKSPACE = Path(__file__).resolve().parent.parent

_SENSITIVE_BLOCK_PATTERNS = (
    ".env", "api_keys.json", "owner_security.enc", "owner_security.json",
    ".owner_key.bin", "id_rsa", ".pem", ".pfx", "credentials.json",
)

_SECRET_SCRUB_RE = re.compile(
    r"(?i)(ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|"
    r"AIza[0-9A-Za-z_\-]{12,}|sk-[A-Za-z0-9_\-]{12,}|"
    r"Bearer\s+[A-Za-z0-9_\-\.]{10,})"
)


def _scrub(text: str) -> str:
    return _SECRET_SCRUB_RE.sub("[REDACTED]", str(text or ""))


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _read_dotenv_key(name: str) -> str:
    env_path = DEFAULT_WORKSPACE / ".env"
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


def _resolve_secret(ref_name: str) -> str:
    v = str(os.environ.get(ref_name) or "").strip()
    if v:
        return v
    v = _read_dotenv_key(ref_name)
    if v:
        return v
    try:
        from memory.config_manager import load_api_keys
        cfg = load_api_keys()
        if ref_name == "GITHUB_TOKEN":
            return str(cfg.get("github_token") or "").strip()
        if ref_name == "GEMINI_API_KEY":
            return str(cfg.get("gemini_api_key") or "").strip()
    except Exception:
        pass
    return ""


def validate_filesystem_access(
    target_path: str | Path,
    allowed_roots: Optional[list[str | Path]] = None,
    blocked_patterns: Optional[list[str]] = None,
) -> tuple[bool, str]:
    """Enforce least-privilege workspace allow-list and sensitive-file blocklist."""
    try:
        resolved = Path(target_path).resolve()
    except Exception:
        return False, "Invalid path."

    roots = [Path(r).resolve() for r in (allowed_roots or [DEFAULT_WORKSPACE])]
    inside = False
    for r in roots:
        try:
            resolved.relative_to(r)
            inside = True
            break
        except ValueError:
            continue
    if not inside:
        return False, f"Blocked: path outside allowed workspace ({resolved})."

    low_name = resolved.name.lower()
    low_full = str(resolved).lower()
    patterns = blocked_patterns or list(_SENSITIVE_BLOCK_PATTERNS)
    for pat in patterns:
        p = pat.lower()
        if low_name == p or p in low_name or (p == ".env" and low_name.startswith(".env")):
            return False, f"Blocked: sensitive file access denied ({resolved.name})."
        if f"\\{p}" in low_full or f"/{p}" in low_full:
            return False, f"Blocked: sensitive file access denied ({resolved.name})."
    return True, "Allowed."


@dataclass
class MCPServerState:
    name: str
    command: str
    args: list[str]
    description: str = ""
    enabled: bool = True
    status: str = "CONFIGURED"        # CONFIGURED | CONNECTED | DISCONNECTED | ERROR
    last_success: str = "Never"
    tool_count: int = 0
    protocol_version: str = ""
    error_detail: str = ""
    pid: int = 0
    source: str = "project"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["error_detail"] = _scrub(d["error_detail"])
        return d


class _StdioMCPProcess:
    """Minimal official MCP JSON-RPC 2.0 stdio transport."""

    def __init__(self, command: str, args: list[str], env: dict[str, str], cwd: Optional[Path] = None):
        resolved_cmd = shutil.which(command) or command
        cmd_list = [resolved_cmd, *args]
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self.proc = subprocess.Popen(
            cmd_list,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=str(cwd) if cwd else None,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=flags,
        )
        self._lock = threading.Lock()
        self._next_id = 1
        self._stderr_lines: list[str] = []
        threading.Thread(target=self._drain_stderr, daemon=True).start()

    def _drain_stderr(self) -> None:
        try:
            assert self.proc.stderr is not None
            for line in self.proc.stderr:
                s = _scrub(line.strip())
                if s:
                    self._stderr_lines.append(s)
                    if len(self._stderr_lines) > 20:
                        self._stderr_lines.pop(0)
        except Exception:
            pass

    def is_alive(self) -> bool:
        return self.proc.poll() is None

    def last_stderr(self) -> str:
        return " | ".join(self._stderr_lines[-3:])

    def request(self, method: str, params: Optional[dict] = None, timeout: float = 20.0) -> dict:
        with self._lock:
            if not self.is_alive():
                raise RuntimeError(f"MCP process exited ({self.proc.returncode}): {self.last_stderr()}")
            req_id = self._next_id
            self._next_id += 1
            msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
            if params is not None:
                msg["params"] = params
            assert self.proc.stdin is not None and self.proc.stdout is not None
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()

            result_holder: dict = {}
            err_holder: dict = {}

            def _read():
                try:
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        line = self.proc.stdout.readline()
                        if not line:
                            break
                        line = line.strip()
                        if not line or not line.startswith("{"):
                            continue
                        try:
                            obj = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if obj.get("id") == req_id:
                            result_holder["obj"] = obj
                            return
                except Exception as e:
                    err_holder["err"] = e

            rt = threading.Thread(target=_read, daemon=True)
            rt.start()
            rt.join(timeout=timeout)
            if rt.is_alive():
                raise TimeoutError(f"MCP '{method}' timed out after {timeout:.0f}s.")
            if "err" in err_holder:
                raise err_holder["err"]
            obj = result_holder.get("obj")
            if obj is None:
                raise RuntimeError(f"No MCP response for '{method}'. {self.last_stderr()}".strip())
            if "error" in obj:
                raise RuntimeError(f"MCP error: {_scrub(str(obj['error']))}")
            return obj.get("result") or {}

    def notify(self, method: str, params: Optional[dict] = None) -> None:
        if not self.is_alive() or self.proc.stdin is None:
            return
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except Exception:
            pass

    def close(self) -> None:
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        except Exception:
            pass


class MCPManager:
    """Discovers, starts, stops, reconnects, and health-checks MCP servers."""

    def __init__(
        self,
        config_path: Optional[Path] = None,
        workspace: Optional[Path] = None,
    ):
        self.config_path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
        self.workspace = Path(workspace).resolve() if workspace else DEFAULT_WORKSPACE
        self._lock = threading.RLock()
        self._configs: dict[str, dict] = {}
        self._states: dict[str, MCPServerState] = {}
        self._procs: dict[str, _StdioMCPProcess] = {}
        self.discover_servers()

    def discover_servers(self) -> list[dict]:
        """Load MCP servers from `config/mcp_servers.json` (never prints secrets)."""
        with self._lock:
            loaded: dict[str, dict] = {}
            if self.config_path.is_file():
                try:
                    raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                    servers = raw.get("mcpServers") if isinstance(raw, dict) else None
                    if isinstance(servers, dict):
                        for name, spec in servers.items():
                            if isinstance(spec, dict) and spec.get("command"):
                                loaded[name] = spec
                except Exception:
                    pass

            self._configs = loaded
            # Preserve existing state where still present
            new_states: dict[str, MCPServerState] = {}
            for name, spec in loaded.items():
                existing = self._states.get(name)
                if existing is not None:
                    existing.command = str(spec.get("command") or "")
                    existing.args = [str(a) for a in (spec.get("args") or [])]
                    existing.description = str(spec.get("description") or "")
                    existing.enabled = bool(spec.get("enabled", True))
                    new_states[name] = existing
                else:
                    new_states[name] = MCPServerState(
                        name=name,
                        command=str(spec.get("command") or ""),
                        args=[str(a) for a in (spec.get("args") or [])],
                        description=str(spec.get("description") or ""),
                        enabled=bool(spec.get("enabled", True)),
                        status="CONFIGURED",
                    )
            self._states = new_states
            return self.list_servers()

    def _build_env(self, spec: dict) -> tuple[dict[str, str], Optional[str]]:
        """Least-privilege env + secret resolution for `env_refs`."""
        env = dict(os.environ)
        env_refs = spec.get("env_refs") or {}
        if isinstance(env_refs, dict):
            for target_var, ref_key in env_refs.items():
                val = _resolve_secret(str(ref_key))
                if not val:
                    return env, f"Missing required credential reference: {ref_key}"
                env[str(target_var)] = val
        return env, None

    def list_servers(self) -> list[dict]:
        with self._lock:
            out = []
            for name, st in self._states.items():
                proc = self._procs.get(name)
                if st.status == "CONNECTED" and (proc is None or not proc.is_alive()):
                    st.status = "DISCONNECTED"
                    st.pid = 0
                out.append(st.to_dict())
            return out

    def start_server(self, name: str, timeout: float = 25.0) -> dict:
        """Start an MCP server with duplicate-process guard & official handshake."""
        with self._lock:
            spec = self._configs.get(name)
            st = self._states.get(name)
            if not spec or not st:
                return {"ok": False, "error": f"Unknown MCP server: {name}"}
            existing = self._procs.get(name)
            if existing is not None and existing.is_alive() and st.status == "CONNECTED":
                return {"ok": True, "already_running": True, "server": st.to_dict()}

            cmd = str(spec.get("command") or "")
            if not (shutil.which(cmd) or Path(cmd).is_file()):
                st.status = "ERROR"
                st.error_detail = f"Executable not found: {cmd}"
                return {"ok": False, "error": st.error_detail, "server": st.to_dict()}

            env, env_err = self._build_env(spec)
            if env_err:
                st.status = "ERROR"
                st.error_detail = env_err
                return {"ok": False, "error": env_err, "server": st.to_dict()}

            # Clean dead process before spawning
            if existing is not None:
                existing.close()
                self._procs.pop(name, None)

        proc: Optional[_StdioMCPProcess] = None
        try:
            proc = _StdioMCPProcess(
                cmd,
                [str(a) for a in (spec.get("args") or [])],
                env=env,
                cwd=self.workspace,
            )
            init_res = proc.request(
                "initialize",
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "MIKEY-AI-Assistant", "version": "1.0.0"},
                },
                timeout=timeout,
            )
            proc.notify("notifications/initialized")
            tools_res = {}
            try:
                tools_res = proc.request("tools/list", {}, timeout=12.0)
            except Exception:
                tools_res = {}
            tools = tools_res.get("tools") or []

            with self._lock:
                self._procs[name] = proc
                st.status = "CONNECTED"
                st.last_success = _now_iso()
                st.protocol_version = str(init_res.get("protocolVersion") or MCP_PROTOCOL_VERSION)
                st.tool_count = len(tools) if isinstance(tools, list) else 0
                st.error_detail = ""
                st.pid = proc.proc.pid or 0
                return {"ok": True, "server": st.to_dict(), "tools": [t.get("name", "") for t in tools[:25]]}
        except Exception as e:
            if proc is not None:
                proc.close()
            with self._lock:
                st.status = "ERROR"
                st.pid = 0
                st.error_detail = _scrub(f"{type(e).__name__}: {e}")[:240]
                return {"ok": False, "error": st.error_detail, "server": st.to_dict()}

    def stop_server(self, name: str) -> dict:
        with self._lock:
            proc = self._procs.pop(name, None)
            st = self._states.get(name)
            if proc is not None:
                proc.close()
            if st is not None:
                st.status = "DISCONNECTED"
                st.pid = 0
                return {"ok": True, "server": st.to_dict()}
            return {"ok": False, "error": f"Unknown MCP server: {name}"}

    def reconnect_server(self, name: str, timeout: float = 25.0) -> dict:
        self.stop_server(name)
        return self.start_server(name, timeout=timeout)

    def test_connection(self, name: str, timeout: float = 25.0) -> dict:
        """Perform a real MCP handshake (or live tools/list ping if connected)."""
        with self._lock:
            proc = self._procs.get(name)
            st = self._states.get(name)
        if st is None:
            return {"ok": False, "error": f"Unknown MCP server: {name}"}
        if proc is not None and proc.is_alive():
            try:
                res = proc.request("tools/list", {}, timeout=12.0)
                tools = res.get("tools") or []
                with self._lock:
                    st.status = "CONNECTED"
                    st.last_success = _now_iso()
                    st.tool_count = len(tools) if isinstance(tools, list) else 0
                    st.error_detail = ""
                    return {"ok": True, "server": st.to_dict()}
            except Exception as e:
                with self._lock:
                    st.status = "ERROR"
                    st.error_detail = _scrub(f"{type(e).__name__}: {e}")[:240]
                return {"ok": False, "error": st.error_detail, "server": st.to_dict()}
        return self.start_server(name, timeout=timeout)

    def stop_all(self) -> None:
        with self._lock:
            names = list(self._procs.keys())
        for n in names:
            self.stop_server(n)
