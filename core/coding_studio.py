"""
core/coding_studio.py — MIKEY Autonomous Software Engineering Studio Core.

Integrates and reuses MIKEY's existing engines without duplicating them:
- `core.master_supervisor` (orchestration, role & provider routing)
- `core.accuracy_engine` (command safety validation & AST/JSON checks)
- `core.task_memory` (persistent project-specific context)
- `core.privacy_shield` (prevents secret/financial exposure)
- `core.dev_agent_quality` (reused when running deeper checks)
"""

from __future__ import annotations

import ast
import difflib
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional

_SKIP_DIRS: frozenset[str] = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    ".mikey_backups", "dist", "build", ".next",
})

_SECRET_PAT_RE = re.compile(
    r"(?i)(ghp_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|"
    r"AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{20,})"
)

SUPPORTED_TEMPLATES: tuple[str, ...] = (
    "html_web", "python_app", "fastapi_api",
    "react_vite", "nextjs", "fullstack_react_fastapi",
)


def _safe_resolve(workspace: Path, rel_path: str) -> Path:
    root = workspace.resolve()
    target = (root / rel_path).resolve()
    if root != target and root not in target.parents:
        raise PermissionError(f"Path escapes workspace sandbox: {rel_path}")
    return target


def list_workspace_files(workspace: str | Path, max_files: int = 300) -> list[str]:
    root = Path(workspace).resolve()
    if not root.is_dir():
        return []
    out: list[str] = []
    for cur, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        for fn in sorted(files):
            full = Path(cur) / fn
            out.append(str(full.relative_to(root)).replace("\\", "/"))
            if len(out) >= max_files:
                return out
    return out


def read_workspace_file(workspace: str | Path, rel_path: str) -> dict[str, Any]:
    root = Path(workspace).resolve()
    try:
        target = _safe_resolve(root, rel_path)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    if not target.is_file():
        return {"ok": False, "error": f"File not found: {rel_path}"}
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
        return {"ok": True, "path": rel_path, "content": text, "size": len(text)}
    except Exception as exc:
        return {"ok": False, "error": f"Read failed: {exc}"}


def write_workspace_file(workspace: str | Path, rel_path: str, content: str) -> dict[str, Any]:
    root = Path(workspace).resolve()
    try:
        target = _safe_resolve(root, rel_path)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        from core.privacy_shield import scan_text
        ps = scan_text(content, source="coding_studio.write")
        if ps.blocked:
            return {"ok": False, "error": ps.alert}
    except Exception:
        pass
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".mikey_tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
        return {"ok": True, "path": rel_path, "bytes": len(content.encode("utf-8"))}
    except Exception as exc:
        return {"ok": False, "error": f"Write failed: {exc}"}


def create_project(
    target_dir: str | Path,
    *,
    name: str,
    template: str = "html_web",
    description: str = "",
) -> dict[str, Any]:
    """Generate a real runnable multi-file project inside `target_dir`."""
    tpl = (template or "html_web").strip().lower()
    if tpl not in SUPPORTED_TEMPLATES:
        return {"ok": False, "error": f"Unsupported template '{tpl}'. Use: {SUPPORTED_TEMPLATES}"}
    root = Path(target_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    proj_name = (name or root.name or "MIKEY Project").strip()
    desc = (description or f"{proj_name} created by MIKEY Coding Studio.").strip()

    files: dict[str, str] = {}
    if tpl == "html_web":
        files = {
            "index.html": f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{proj_name}</title>
  <link rel="stylesheet" href="styles.css" />
</head>
<body>
  <main class="glass-card">
    <h1>{proj_name}</h1>
    <p>{desc}</p>
    <button id="actionBtn" type="button">Run Demo Action</button>
    <div id="status" class="status">Ready</div>
  </main>
  <script src="app.js"></script>
</body>
</html>
""",
            "styles.css": """* { box-sizing: border-box; margin: 0; padding: 0; }
body {
  min-height: 100vh;
  display: grid;
  place-items: center;
  font-family: 'Segoe UI', system-ui, sans-serif;
  background: radial-gradient(circle at 50% 35%, #0c2b4a, #040c18);
  color: #eaf6ff;
}
.glass-card {
  width: min(92vw, 480px);
  padding: 2rem;
  border-radius: 18px;
  background: rgba(16, 52, 92, 0.38);
  border: 1px solid rgba(124, 238, 255, 0.45);
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.45);
}
h1 { margin-bottom: 0.75rem; color: #00e5ff; }
p { margin-bottom: 1.25rem; line-height: 1.5; color: #cde9ff; }
button {
  padding: 0.65rem 1.2rem;
  border-radius: 10px;
  border: 1px solid #38bdf8;
  background: rgba(0, 229, 255, 0.16);
  color: #ffffff;
  font-weight: 600;
  cursor: pointer;
}
button:hover { background: rgba(0, 229, 255, 0.28); }
.status { margin-top: 1rem; font-size: 0.9rem; color: #7ceeff; }
""",
            "app.js": """document.getElementById('actionBtn')?.addEventListener('click', () => {
  const el = document.getElementById('status');
  if (el) el.textContent = 'Interactive check passed at ' + new Date().toLocaleTimeString();
});
""",
            "README.md": f"# {proj_name}\n\n{desc}\n\nOpen `index.html` in a browser to preview.\n",
        }
    elif tpl == "python_app":
        files = {
            "app.py": f'''"""{proj_name} — {desc}"""


def greet(name: str = "World") -> str:
    return f"Hello, {{name}} from {proj_name}!"


if __name__ == "__main__":
    print(greet())
''',
            "test_app.py": """from app import greet


def test_greet():
    assert "Hello" in greet("MIKEY")
""",
            "README.md": f"# {proj_name}\n\n{desc}\n\nRun: `python app.py`\n",
        }
    elif tpl == "react_vite":
        files = {
            "package.json": json.dumps({
                "name": re.sub(r"[^a-z0-9\-]", "-", proj_name.lower()),
                "private": True,
                "version": "0.1.0",
                "type": "module",
                "scripts": {"dev": "vite", "build": "vite build", "preview": "vite preview"},
                "dependencies": {"react": "^18.3.1", "react-dom": "^18.3.1"},
                "devDependencies": {"@vitejs/plugin-react": "^4.3.1", "vite": "^5.4.0"},
            }, indent=2),
            "vite.config.js": "import { defineConfig } from 'vite';\nimport react from '@vitejs/plugin-react';\nexport default defineConfig({ plugins: [react()] });\n",
            "index.html": f'<!DOCTYPE html>\n<html lang="en">\n<head><meta charset="UTF-8" /><meta name="viewport" content="width=device-width, initial-scale=1.0" /><title>{proj_name}</title></head>\n<body><div id="root"></div><script type="module" src="/src/main.jsx"></script></body>\n</html>\n',
            "src/main.jsx": "import React from 'react';\nimport ReactDOM from 'react-dom/client';\nimport App from './App.jsx';\nimport './styles/app.css';\nReactDOM.createRoot(document.getElementById('root')).render(<React.StrictMode><App /></React.StrictMode>);\n",
            "src/App.jsx": f"export default function App() {{\n  return <main className=\"card\"><h1>{proj_name}</h1><p>{desc}</p></main>;\n}}\n",
            "src/styles/app.css": "body{margin:0;min-height:100vh;display:grid;place-items:center;background:#040c18;color:#eaf6ff;font-family:'Segoe UI',sans-serif;}.card{padding:2rem;border-radius:16px;background:rgba(16,52,92,0.4);border:1px solid rgba(124,238,255,0.45);}\n",
            ".gitignore": "node_modules/\ndist/\n.env\n",
            ".env.example": "# Add public/non-secret config keys here\nVITE_APP_NAME=" + proj_name + "\n",
            "README.md": f"# {proj_name}\n\n{desc}\n\nInstall: `npm install`\nRun: `npm run dev`\n",
        }
    elif tpl == "nextjs":
        files = {
            "package.json": json.dumps({
                "name": re.sub(r"[^a-z0-9\-]", "-", proj_name.lower()),
                "private": True,
                "version": "0.1.0",
                "scripts": {"dev": "next dev", "build": "next build", "start": "next start"},
                "dependencies": {"next": "^15.0.0", "react": "^19.0.0", "react-dom": "^19.0.0"},
            }, indent=2),
            "next.config.ts": "import type { NextConfig } from 'next';\nconst nextConfig: NextConfig = {};\nexport default nextConfig;\n",
            "app/layout.tsx": f"export const metadata = {{ title: '{proj_name}', description: '{desc}' }};\nexport default function RootLayout({{ children }}: {{ children: React.ReactNode }}) {{ return <html lang=\"en\"><body>{{children}}</body></html>; }}\n",
            "app/page.tsx": f"export default function Page() {{\n  return <main style={{{{padding:'3rem',fontFamily:'sans-serif'}}}}><h1>{proj_name}</h1><p>{desc}</p></main>;\n}}\n",
            ".gitignore": "node_modules/\n.next/\n.env\n",
            ".env.example": "NEXT_PUBLIC_APP_NAME=" + proj_name + "\n",
            "README.md": f"# {proj_name}\n\n{desc}\n\nInstall: `npm install`\nRun: `npm run dev`\n",
        }
    elif tpl == "fullstack_react_fastapi":
        files = {
            "backend/main.py": f'"""{proj_name} FastAPI Backend."""\nfrom fastapi import FastAPI\n\napp = FastAPI(title="{proj_name}")\n\n@app.get("/api/health")\ndef health():\n    return {{"status": "ok", "project": "{proj_name}"}}\n',
            "backend/requirements.txt": "fastapi\nuvicorn\npydantic\n",
            "frontend/package.json": json.dumps({
                "name": re.sub(r"[^a-z0-9\-]", "-", proj_name.lower()) + "-ui",
                "private": True,
                "scripts": {"dev": "vite", "build": "vite build"},
                "dependencies": {"react": "^18.3.1", "react-dom": "^18.3.1"},
                "devDependencies": {"@vitejs/plugin-react": "^4.3.1", "vite": "^5.4.0"},
            }, indent=2),
            "frontend/index.html": f'<!DOCTYPE html><html><head><meta charset="UTF-8" /><title>{proj_name}</title></head><body><div id="root"></div><script type="module" src="/src/main.jsx"></script></body></html>\n',
            "frontend/src/main.jsx": "import React from 'react';\nimport ReactDOM from 'react-dom/client';\nimport App from './App.jsx';\nReactDOM.createRoot(document.getElementById('root')).render(<App />);\n",
            "frontend/src/App.jsx": f"export default function App() {{ return <main><h1>{proj_name}</h1><p>{desc}</p></main>; }}\n",
            ".gitignore": "node_modules/\n.venv/\n__pycache__/\n.env\ndist/\n",
            ".env.example": "BACKEND_URL=http://127.0.0.1:8000\n",
            "README.md": f"# {proj_name}\n\nFull-stack React + FastAPI project.\n\nBackend: `uvicorn backend.main:app --reload`\nFrontend: `cd frontend && npm install && npm run dev`\n",
        }
    else:  # fastapi_api
        files = {
            "main.py": f'''"""{proj_name} FastAPI Backend — {desc}"""
from fastapi import FastAPI

app = FastAPI(title="{proj_name}")


@app.get("/health")
def health():
    return {{"status": "ok", "project": "{proj_name}"}}
''',
            "requirements.txt": "fastapi\nuvicorn\n",
            "README.md": f"# {proj_name}\n\n{desc}\n\nRun: `uvicorn main:app --reload`\n",
        }

    created: list[str] = []
    for rel, body in files.items():
        res = write_workspace_file(root, rel, body)
        if not res["ok"]:
            return {"ok": False, "error": res["error"], "created": created}
        created.append(rel)

    # Persist project context using existing core.task_memory
    try:
        from core.task_memory import save_task
        save_task(
            project_name=proj_name,
            project_path=str(root),
            current_progress=f"Generated {tpl} project with {len(created)} files.",
            successful_actions=[f"Created {f}" for f in created],
        )
    except Exception:
        pass

    return {"ok": True, "workspace": str(root), "template": tpl, "created": created}


def run_workspace_command(
    workspace: str | Path,
    command: str,
    *,
    timeout_s: int = 30,
    owner_approved: bool = False,
) -> dict[str, Any]:
    """Execute a controlled command inside `workspace` with safety validation."""
    cmd = (command or "").strip()
    if not cmd:
        return {"ok": False, "error": "Empty command."}
    root = Path(workspace).resolve()
    if not root.is_dir():
        return {"ok": False, "error": f"Workspace not found: {root}"}

    try:
        from core.accuracy_engine import validate_command
        perm = validate_command("run_shell", cmd, owner_approved=owner_approved)
        if not perm.get("allowed", False) and perm.get("decision") in ("DENIED_PRIVACY_SHIELD", "APPROVAL_REQUIRED"):
            return {"ok": False, "error": perm.get("reason", "Command blocked by policy."), "decision": perm.get("decision")}
    except Exception:
        pass

    t0 = time.perf_counter()
    try:
        kwargs: dict[str, Any] = {
            "cwd": str(root),
            "shell": True,
            "capture_output": True,
            "text": True,
            "timeout": max(3, min(120, int(timeout_s))),
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        cp = subprocess.run(cmd, **kwargs)
        return {
            "ok": cp.returncode == 0,
            "returncode": cp.returncode,
            "stdout": (cp.stdout or "")[-6000:],
            "stderr": (cp.stderr or "")[-4000:],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": f"Timed out after {timeout_s}s.", "elapsed_ms": timeout_s * 1000.0}
    except Exception as exc:
        return {"ok": False, "returncode": -1, "stdout": "", "stderr": f"{type(exc).__name__}: {exc}", "elapsed_ms": 0.0}


def scan_workspace_quality(workspace: str | Path) -> dict[str, Any]:
    """Real static quality check: Python AST syntax, JSON syntax, and exposed secret scan."""
    root = Path(workspace).resolve()
    files = list_workspace_files(root)
    issues: list[dict[str, str]] = []
    checked = 0

    for rel in files:
        full = root / rel
        ext = full.suffix.lower()
        if ext not in (".py", ".json", ".js", ".ts", ".html", ".css"):
            continue
        checked += 1
        try:
            body = full.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            issues.append({"file": rel, "severity": "ERROR", "message": f"Unreadable file: {exc}"})
            continue
        if _SECRET_PAT_RE.search(body):
            issues.append({"file": rel, "severity": "CRITICAL", "message": "Possible hardcoded API token/secret detected."})
        if ext == ".py":
            try:
                ast.parse(body, filename=rel)
            except SyntaxError as exc:
                issues.append({"file": rel, "severity": "ERROR", "message": f"Python syntax error line {exc.lineno}: {exc.msg}"})
        elif ext == ".json":
            try:
                json.loads(body)
            except Exception as exc:
                issues.append({"file": rel, "severity": "ERROR", "message": f"Invalid JSON: {exc}"})

    return {
        "ok": len(issues) == 0,
        "files_checked": checked,
        "issue_count": len(issues),
        "issues": issues,
    }


def git_checkpoint(workspace: str | Path, message: str = "checkpoint: mikey coding studio") -> dict[str, Any]:
    """Create a safe local Git commit checkpoint without touching any remote."""
    root = Path(workspace).resolve()
    if not (root / ".git").is_dir():
        r_init = run_workspace_command(root, "git init")
        if not r_init["ok"]:
            return {"ok": False, "error": f"git init failed: {r_init.get('stderr') or r_init.get('error')}"}
    run_workspace_command(root, "git add -A")
    st = run_workspace_command(root, "git status --short")
    if not (st.get("stdout") or "").strip():
        return {"ok": True, "message": "Nothing to commit — workspace clean.", "committed": False}
    safe_msg = re.sub(r'["`$]', "", (message or "checkpoint"))[:100]
    cm = run_workspace_command(root, f'git commit -m "{safe_msg}"')
    return {
        "ok": cm["ok"],
        "committed": cm["ok"],
        "stdout": cm.get("stdout", ""),
        "stderr": cm.get("stderr", ""),
    }


# ── Phase 1: Structured Multi-File Changeset Engine ─────────────────────────

def _sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


@dataclass
class FileChange:
    path: str
    operation: str           # create | modify | delete
    proposed_content: str = ""
    original_hash: str = ""
    summary: str = ""
    validation_status: str = "PENDING"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_unified_diff(old_text: str, new_text: str, path: str) -> str:
    lines = difflib.unified_diff(
        (old_text or "").splitlines(keepends=True),
        (new_text or "").splitlines(keepends=True),
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
    )
    return "".join(lines)


def validate_changeset(workspace: str | Path, changes: list[FileChange]) -> dict[str, Any]:
    root = Path(workspace).resolve()
    diffs: list[dict[str, Any]] = []
    errors: list[str] = []

    for ch in changes:
        try:
            target = _safe_resolve(root, ch.path)
        except PermissionError as exc:
            ch.validation_status = "BLOCKED_PATH"
            errors.append(str(exc))
            continue

        old_text = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
        if ch.original_hash and target.is_file() and _sha256_text(old_text) != ch.original_hash:
            ch.validation_status = "STALE_HASH"
            errors.append(f"Stale hash conflict on {ch.path} — file changed since planning.")
            continue

        if ch.operation in ("create", "modify"):
            try:
                from core.privacy_shield import scan_text
                ps = scan_text(ch.proposed_content, source="coding_studio.changeset")
                if ps.blocked:
                    ch.validation_status = "BLOCKED_PRIVACY"
                    errors.append(f"Privacy Shield blocked {ch.path}: {ps.alert}")
                    continue
            except Exception:
                pass
            if ch.path.lower().endswith(".py"):
                try:
                    ast.parse(ch.proposed_content, filename=ch.path)
                except SyntaxError as exc:
                    ch.validation_status = "SYNTAX_ERROR"
                    errors.append(f"Syntax error in {ch.path} line {exc.lineno}: {exc.msg}")
                    continue
            elif ch.path.lower().endswith(".json"):
                try:
                    json.loads(ch.proposed_content)
                except Exception as exc:
                    ch.validation_status = "INVALID_JSON"
                    errors.append(f"Invalid JSON in {ch.path}: {exc}")
                    continue

        ch.validation_status = "VALID"
        diff_txt = compute_unified_diff(old_text, "" if ch.operation == "delete" else ch.proposed_content, ch.path)
        diffs.append({"path": ch.path, "operation": ch.operation, "summary": ch.summary, "diff": diff_txt})

    return {"ok": len(errors) == 0, "errors": errors, "diffs": diffs}


def apply_changeset(workspace: str | Path, changes: list[FileChange]) -> dict[str, Any]:
    """Validate and apply a multi-file changeset atomically with rollback snapshot."""
    val = validate_changeset(workspace, changes)
    if not val["ok"]:
        return {"ok": False, "errors": val["errors"], "diffs": val["diffs"], "applied": []}

    root = Path(workspace).resolve()
    snapshot: dict[str, Optional[str]] = {}
    applied: list[str] = []
    for ch in changes:
        target = _safe_resolve(root, ch.path)
        snapshot[ch.path] = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else None
        if ch.operation == "delete":
            if target.is_file():
                target.unlink()
        else:
            res = write_workspace_file(root, ch.path, ch.proposed_content)
            if not res["ok"]:
                revert_snapshot(root, snapshot)
                return {"ok": False, "errors": [res["error"]], "applied": []}
        applied.append(ch.path)

    return {"ok": True, "applied": applied, "diffs": val["diffs"], "snapshot": snapshot}


def revert_snapshot(workspace: str | Path, snapshot: dict[str, Optional[str]]) -> dict[str, Any]:
    root = Path(workspace).resolve()
    restored: list[str] = []
    for rel, old_body in (snapshot or {}).items():
        try:
            target = _safe_resolve(root, rel)
            if old_body is None:
                if target.is_file():
                    target.unlink()
            else:
                write_workspace_file(root, rel, old_body)
            restored.append(rel)
        except Exception:
            continue
    return {"ok": True, "restored": restored}


# ── Phase 4: Bounded Self-Repair Loop ───────────────────────────────────────

def run_self_repair_loop(
    workspace: str | Path,
    test_command: str,
    repair_fn: Callable[[str, int], bool],
    *,
    max_attempts: int = 5,
) -> dict[str, Any]:
    """
    Execute `test_command`; on failure call `repair_fn(error_text, attempt)`.
    Stops on pass, repeated identical failure hash, or `max_attempts`.
    """
    root = Path(workspace).resolve()
    seen_errors: set[str] = set()
    history: list[dict[str, Any]] = []
    cap = max(1, min(5, int(max_attempts)))

    for attempt in range(1, cap + 1):
        run = run_workspace_command(root, test_command)
        if run.get("ok"):
            return {
                "ok": True,
                "attempts": attempt,
                "status": "PASSED",
                "history": history,
                "stdout": run.get("stdout", ""),
            }
        err_text = ((run.get("stderr") or "") + "\n" + (run.get("stdout") or "")).strip()
        err_fp = _sha256_text(err_text)
        history.append({"attempt": attempt, "error_fp": err_fp, "error": err_text[:400]})
        if err_fp in seen_errors:
            return {"ok": False, "attempts": attempt, "status": "STOPPED_REPEATED_ERROR", "history": history}
        seen_errors.add(err_fp)
        if attempt >= cap:
            break
        try:
            fixed = bool(repair_fn(err_text, attempt))
        except Exception as exc:
            history[-1]["repair_error"] = str(exc)
            return {"ok": False, "attempts": attempt, "status": "REPAIR_ERROR", "history": history}
        if not fixed:
            return {"ok": False, "attempts": attempt, "status": "NO_FIX_PRODUCED", "history": history}

    return {"ok": False, "attempts": cap, "status": "MAX_ATTEMPTS_REACHED", "history": history}


# ── Phase 5: Safe Localhost Static Preview Server ───────────────────────────

class _QuietHandler(SimpleHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        super().do_GET()

    def log_message(self, format: str, *args: Any) -> None:
        return


def start_static_preview(workspace: str | Path) -> dict[str, Any]:
    """Start a localhost-only (127.0.0.1) preview server on an ephemeral port."""
    root = Path(workspace).resolve()
    if not root.is_dir():
        return {"ok": False, "error": f"Workspace not found: {root}"}
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    handler = partial(_QuietHandler, directory=str(root))
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True, name="mikey-studio-preview")
    th.start()
    return {"ok": True, "url": f"http://127.0.0.1:{port}/", "port": port, "server": srv}


def stop_static_preview(handle: dict[str, Any]) -> None:
    srv = (handle or {}).get("server")
    if srv is not None:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass


# ── Phase 7: Automated Localhost Browser Smoke Test ─────────────────────────

def run_browser_smoke_test(url: str, screenshot_path: str | Path | None = None) -> dict[str, Any]:
    """Run a Playwright headless Edge smoke test restricted strictly to localhost."""
    if not (url or "").startswith(("http://127.0.0.1", "http://localhost")):
        return {"ok": False, "error": "Browser tests are restricted to localhost/127.0.0.1 targets only."}
    console_errors: list[str] = []
    failed_reqs: list[str] = []
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 720})
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("requestfailed", lambda req: failed_reqs.append(req.url))
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            title = page.title()
            if screenshot_path:
                sp = Path(screenshot_path)
                sp.parent.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(sp))
            browser.close()
        return {
            "ok": len(console_errors) == 0 and len(failed_reqs) == 0,
            "title": title,
            "console_errors": console_errors,
            "failed_requests": failed_reqs,
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


# ── Phase 8: Incremental AST Project Context Indexer ────────────────────────

class ProjectIndex:
    """Project-specific incremental symbol & import indexer (zero external embeddings required)."""

    _IGNORED_NAMES = frozenset({".env", "api_keys.json", "owner_security.enc", "career_profile.json"})

    def __init__(self, workspace: str | Path):
        self.workspace = Path(workspace).resolve()
        self._hashes: dict[str, str] = {}
        self.entries: dict[str, dict[str, Any]] = {}

    def build_incremental(self) -> dict[str, Any]:
        updated = 0
        skipped = 0
        files = list_workspace_files(self.workspace)
        live_set = set(files)
        for stale in list(self.entries.keys()):
            if stale not in live_set:
                self.entries.pop(stale, None)
                self._hashes.pop(stale, None)

        for rel in files:
            name = Path(rel).name.lower()
            if name in self._IGNORED_NAMES or name.endswith((".enc", ".key", ".pem")):
                continue
            ext = Path(rel).suffix.lower()
            if ext not in (".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".css"):
                continue
            full = self.workspace / rel
            try:
                body = full.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            h = _sha256_text(body)
            if self._hashes.get(rel) == h:
                skipped += 1
                continue
            self._hashes[rel] = h
            updated += 1
            symbols: list[str] = []
            imports: list[str] = []
            if ext == ".py":
                try:
                    tree = ast.parse(body, filename=rel)
                    for node in ast.walk(tree):
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            symbols.append(node.name)
                        elif isinstance(node, ast.Import):
                            imports.extend(a.name for a in node.names)
                        elif isinstance(node, ast.ImportFrom) and node.module:
                            imports.append(node.module)
                except SyntaxError:
                    pass
            else:
                symbols = re.findall(r"\b(?:function|class|export\s+(?:default\s+)?function)\s+([A-Za-z_]\w*)", body)
                imports = re.findall(r"""from\s+['"]([^'"]+)['"]""", body)
            self.entries[rel] = {
                "path": rel,
                "symbols": sorted(set(symbols))[:40],
                "imports": sorted(set(imports))[:30],
                "snippet": body[:240],
            }
        return {"ok": True, "total_indexed": len(self.entries), "updated": updated, "unchanged": skipped}

    def retrieve_context(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        terms = [t for t in re.findall(r"[a-zA-Z0-9_]{3,}", (query or "").lower())]
        scored: list[tuple[int, dict[str, Any]]] = []
        for entry in self.entries.values():
            hay = (
                entry["path"] + " " + " ".join(entry["symbols"]) + " " + " ".join(entry["imports"])
            ).lower()
            score = sum(2 if t in " ".join(entry["symbols"]).lower() else 1 for t in terms if t in hay)
            if score > 0:
                scored.append((score, entry))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [e for _, e in scored[:top_k]]
