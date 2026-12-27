"""
core/dev_agent_quality.py — Production Quality Gates, Role Orchestration,
Anti-Repeat Debug Tracking, and 10-Phase Persistent State for MIKEY DevAgent.

Reuses MIKEY's existing `core.gemini`, `core.privacy_shield`, and `core.code_checks`.
Never fabricates test results, never exposes secrets, never repeats a failed fix.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

TEN_PHASES: tuple[str, ...] = (
    "UNDERSTAND",
    "PLAN",
    "DESIGN",
    "IMPLEMENT",
    "TEST",
    "DEBUG",
    "REVIEW",
    "IMPROVE",
    "FINAL_VERIFY",
    "REPORT",
)

# Role-based orchestration settings (separate planning, coding, UI, debugging, review)
ROLE_CONFIG: dict[str, dict] = {
    "planner": {
        "tier": "smart",
        "timeout_ms": 90000,
        "prefer_cloud": True,
        "directive": "Produce a concrete, dependency-ordered plan naming exact files, interfaces, risks, and acceptance criteria.",
    },
    "architect": {
        "tier": "smart",
        "timeout_ms": 90000,
        "prefer_cloud": True,
        "directive": "Analyze project structure, entry points, and module dependencies before recommending changes.",
    },
    "coder": {
        "tier": "smart",
        "timeout_ms": 180000,
        "prefer_cloud": True,
        "directive": "Write complete, idiomatic, production-ready code with zero placeholders or silent truncation.",
    },
    "ui_designer": {
        "tier": "smart",
        "timeout_ms": 150000,
        "prefer_cloud": True,
        "directive": "Design responsive, accessible, high-contrast UI with consistent design tokens, spacing, loading/empty/error states.",
    },
    "debugger": {
        "tier": "smart",
        "timeout_ms": 120000,
        "prefer_cloud": True,
        "directive": "Follow OBSERVE -> REPRODUCE -> DIAGNOSE -> ROOT CAUSE -> TARGETED FIX -> VERIFY. Never apply blind edits.",
    },
    "reviewer": {
        "tier": "smart",
        "timeout_ms": 90000,
        "prefer_cloud": True,
        "directive": "Critically review for bugs, regressions, security issues, performance bottlenecks, and missing edge cases.",
    },
}

_SECRET_RE = re.compile(
    r"(?i)(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"AIza[0-9A-Za-z_\-]{25,}|sk-[A-Za-z0-9_\-]{20,})"
)


def has_secret_leak(texts: dict[str, str]) -> list[str]:
    """Return relative paths whose content appears to contain a hardcoded secret."""
    flagged: list[str] = []
    for rel, content in (texts or {}).items():
        if _SECRET_RE.search(str(content or "")):
            flagged.append(rel)
    return flagged


# ── Anti-Repeat Debug Attempt Tracker ────────────────────────────────────────

class DebugAttemptTracker:
    """Prevents DevAgent from repeatedly applying the exact same failed patch."""

    def __init__(self, max_attempts_per_file: int = 3):
        self.max_attempts_per_file = max(1, int(max_attempts_per_file))
        self._seen: dict[str, set[str]] = {}
        self._history: list[dict] = []

    @staticmethod
    def _fingerprint(error: str, code: str) -> str:
        err_norm = re.sub(r"\s+", " ", (error or "").strip())[:300]
        h = hashlib.sha256(f"{err_norm}\n---\n{code}".encode("utf-8", errors="ignore")).hexdigest()
        return h[:16]

    def can_apply(self, rel: str, error: str, candidate_code: str) -> tuple[bool, str]:
        fp = self._fingerprint(error, candidate_code)
        used = self._seen.setdefault(rel, set())
        if len(used) >= self.max_attempts_per_file:
            return False, f"Max debug attempts ({self.max_attempts_per_file}) reached for {rel}."
        if fp in used:
            return False, f"Duplicate failed fix skipped for {rel} (fingerprint {fp})."
        return True, fp

    def record(self, rel: str, error: str, candidate_code: str, resolved: bool) -> str:
        fp = self._fingerprint(error, candidate_code)
        self._seen.setdefault(rel, set()).add(fp)
        self._history.append({
            "file": rel,
            "fingerprint": fp,
            "error_preview": str(error or "")[:180],
            "resolved": bool(resolved),
            "timestamp": time.strftime("%H:%M:%S"),
        })
        return fp

    def summary(self) -> list[dict]:
        return list(self._history)


# ── 10-Phase Persistent Task State & Resume ──────────────────────────────────

class DevTaskState:
    """Atomic JSON checkpoint store for DevAgent's 10-phase workflow."""

    def __init__(self, folder: str | Path, instruction: str = ""):
        self.folder = Path(folder).resolve()
        self.path = self.folder / ".mikey_dev" / "dev_agent_state.json"
        self.data: dict = {
            "folder": str(self.folder),
            "instruction": (instruction or "").strip(),
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "current_phase": "UNDERSTAND",
            "completed_phases": [],
            "files_modified": [],
            "architecture_notes": [],
            "errors": [],
            "test_results": {},
            "runtime_checks": {},
            "api_checks": {},
            "browser_checks": {},
            "screenshots": [],
            "review_report": {},
            "gates": {},
            "status": "running",
        }

    def mark_phase(self, phase: str, *, completed: bool = True, note: str = "") -> None:
        p = phase.upper()
        self.data["current_phase"] = p
        self.data["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        if completed and p not in self.data["completed_phases"]:
            self.data["completed_phases"].append(p)
        if note:
            self.data["architecture_notes"].append(f"[{p}] {note[:240]}")
        self.save()

    def record_error(self, stage: str, error: str) -> None:
        clean = _SECRET_RE.sub("[REDACTED]", str(error or ""))[:300]
        self.data["errors"].append({
            "stage": stage, "error": clean, "time": time.strftime("%H:%M:%S"),
        })
        self.save()

    def is_phase_done(self, phase: str) -> bool:
        return phase.upper() in self.data.get("completed_phases", [])

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    @classmethod
    def load(cls, folder: str | Path) -> Optional["DevTaskState"]:
        p = Path(folder).resolve() / ".mikey_dev" / "dev_agent_state.json"
        if not p.is_file():
            return None
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            st = cls(folder, raw.get("instruction", ""))
            st.data = raw
            return st
        except Exception:
            return None


# ── Quality Gates Engine ─────────────────────────────────────────────────────

def evaluate_quality_gates(
    *,
    plan_valid: bool,
    written_files: dict[str, str],
    syntax_problems: dict[str, str],
    tests_executed: bool,
    tests_passed: Optional[bool],
    ui_inspected: bool = False,
    is_ui_task: bool = False,
) -> dict:
    """
    Evaluate mandatory completion gates. Never marks unexecuted checks as PASS.
    Statuses: PASS | FAIL | NOT_VERIFIED | BLOCKED
    """
    leaks = has_secret_leak(written_files)
    gates = {
        "plan_valid": "PASS" if plan_valid else "FAIL",
        "files_written": "PASS" if bool(written_files) else "FAIL",
        "syntax_checks": "PASS" if not syntax_problems else "FAIL",
        "tests_executed": (
            "PASS" if (tests_executed and tests_passed is True)
            else "FAIL" if (tests_executed and tests_passed is False)
            else "NOT_VERIFIED"
        ),
        "critical_failures_zero": "PASS" if (plan_valid and not syntax_problems and tests_passed is not False) else "FAIL",
        "no_secrets_leaked": "PASS" if not leaks else "BLOCKED",
        "ui_inspected": (
            "PASS" if ui_inspected
            else "NOT_VERIFIED" if is_ui_task
            else "PASS"
        ),
    }
    blocking = [k for k, v in gates.items() if v in ("FAIL", "BLOCKED")]
    unverified = [k for k, v in gates.items() if v == "NOT_VERIFIED"]
    return {
        "ready": len(blocking) == 0,
        "gates": gates,
        "blocking": blocking,
        "unverified": unverified,
        "secret_leaks": leaks,
    }


# ── Real Multi-Language Static & Test Verification ───────────────────────────

def run_project_verification(folder: str | Path, changed_files: Optional[list[str]] = None) -> dict:
    """Run real syntax checks (`py_compile`, `node --check`, `tsc --noEmit`) + unit tests."""
    root = Path(folder).resolve()
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    results: dict = {"syntax_errors": {}, "typecheck": "NOT_VERIFIED", "tests": {"executed": False}}

    # Python & JS syntax checks on changed files
    for rel in (changed_files or []):
        fp = root / rel
        if not fp.is_file():
            continue
        if fp.suffix == ".py":
            proc = subprocess.run(
                [sys.executable, "-m", "py_compile", str(fp)],
                capture_output=True, text=True, timeout=15, creationflags=flags,
            )
            if proc.returncode != 0:
                results["syntax_errors"][rel] = (proc.stderr or proc.stdout).strip()[:240]
        elif fp.suffix in (".js", ".mjs", ".cjs") and shutil.which("node"):
            proc = subprocess.run(
                ["node", "--check", str(fp)],
                capture_output=True, text=True, timeout=15, creationflags=flags,
            )
            if proc.returncode != 0:
                results["syntax_errors"][rel] = (proc.stderr or proc.stdout).strip()[:240]

    # TypeScript check when tsconfig.json present (prefers project-local tsc — zero global installs)
    if (root / "tsconfig.json").is_file():
        mikey_tsc = Path(__file__).resolve().parent.parent / "avatar_3d" / "node_modules" / ".bin" / (
            "tsc.cmd" if sys.platform == "win32" else "tsc"
        )
        local_tsc = root / "node_modules" / ".bin" / ("tsc.cmd" if sys.platform == "win32" else "tsc")
        tsc_cmd = (
            [str(local_tsc)] if local_tsc.is_file()
            else [str(mikey_tsc)] if mikey_tsc.is_file()
            else ([shutil.which("tsc")] if shutil.which("tsc") else None)
        )
        if tsc_cmd:
            try:
                proc = subprocess.run(
                    [*tsc_cmd, "--noEmit"],
                    cwd=str(root), capture_output=True, text=True, timeout=45, creationflags=flags,
                )
                results["typecheck"] = "PASS" if proc.returncode == 0 else "FAIL"
                results["typecheck_tool"] = tsc_cmd[0]
                if proc.returncode != 0:
                    results["typecheck_output"] = ((proc.stdout or "") + (proc.stderr or "")).strip()[:600]
            except Exception as e:
                results["typecheck"] = "NOT_VERIFIED"
                results["typecheck_output"] = str(e)[:200]
        else:
            results["typecheck"] = "NOT_VERIFIED"

    # Python test runner (pytest if available, else stdlib unittest)
    has_py_tests = any(root.rglob("test_*.py"))
    if has_py_tests:
        import importlib.util
        cmd = (
            [sys.executable, "-m", "pytest", "-q"]
            if importlib.util.find_spec("pytest") is not None
            else [sys.executable, "-m", "unittest", "discover", "-s", str(root), "-p", "test_*.py"]
        )
        try:
            proc = subprocess.run(
                cmd, cwd=str(root), capture_output=True, text=True, timeout=60, creationflags=flags,
            )
            results["tests"] = {
                "executed": True,
                "passed": proc.returncode == 0,
                "runner": "pytest" if "pytest" in cmd else "unittest",
                "output": ((proc.stdout or "") + (proc.stderr or "")).strip()[:600],
            }
        except Exception as e:
            results["tests"] = {"executed": True, "passed": False, "error": str(e)}

    return results


# ── Phase 2: Full-Stack Server Runner, API Verifier & Browser Visual QA ──────

class DevServerHandle:
    """Manages a local dev server subprocess with log capture & clean shutdown."""

    def __init__(self, proc: subprocess.Popen, url: str):
        self.proc = proc
        self.url = url
        self.logs: list[str] = []

    def is_alive(self) -> bool:
        return self.proc.poll() is None

    def collect_logs(self, max_lines: int = 80) -> str:
        return "\n".join(self.logs[-max_lines:])

    def stop(self) -> None:
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=4.0)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        except Exception:
            pass


def start_local_server(
    cmd: list[str],
    cwd: str | Path,
    ready_url: str,
    timeout: float = 15.0,
) -> tuple[bool, Optional[DevServerHandle], str]:
    """Start a local server (shell=False), capture logs, and wait for HTTP readiness."""
    import threading
    import httpx

    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(Path(cwd).resolve()),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )
    except Exception as e:
        return False, None, f"Failed to start server: {e}"

    handle = DevServerHandle(proc, ready_url)

    def _drain():
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                handle.logs.append(line.rstrip())
                if len(handle.logs) > 200:
                    handle.logs.pop(0)
        except Exception:
            pass

    threading.Thread(target=_drain, daemon=True).start()

    deadline = time.monotonic() + max(2.0, timeout)
    while time.monotonic() < deadline:
        if not handle.is_alive():
            return False, handle, f"Server exited early (code {proc.returncode}): {handle.collect_logs(20)}"
        try:
            with httpx.Client(timeout=1.5) as client:
                r = client.get(ready_url)
                if r.status_code < 500:
                    return True, handle, f"Ready (HTTP {r.status_code}) at {ready_url}"
        except Exception:
            pass
        time.sleep(0.25)

    handle.stop()
    return False, handle, f"Server readiness timed out after {timeout:.0f}s: {handle.collect_logs(20)}"


def verify_api_endpoints(base_url: str, checks: list[dict], timeout: float = 5.0) -> dict:
    """Verify real HTTP API endpoints against a running local server."""
    import httpx
    results: list[dict] = []
    passed = 0
    base = base_url.rstrip("/")

    with httpx.Client(timeout=timeout) as client:
        for ch in checks:
            method = str(ch.get("method") or "GET").upper()
            path = str(ch.get("path") or "/")
            expected = int(ch.get("expected_status") or 200)
            payload = ch.get("json")
            t0 = time.monotonic()
            try:
                r = client.request(method, f"{base}{path}", json=payload)
                ms = int((time.monotonic() - t0) * 1000)
                ok = r.status_code == expected
                body_keys = ch.get("expect_keys") or []
                if ok and body_keys:
                    data = r.json()
                    if isinstance(data, dict):
                        ok = all(k in data for k in body_keys)
                if ok:
                    passed += 1
                results.append({
                    "method": method, "path": path, "status": r.status_code,
                    "expected": expected, "latency_ms": ms, "ok": ok,
                })
            except Exception as e:
                results.append({
                    "method": method, "path": path, "status": 0,
                    "expected": expected, "ok": False, "error": f"{type(e).__name__}: {e}",
                })
    return {"ok": passed == len(checks), "passed": passed, "total": len(checks), "results": results}


def run_browser_visual_qa(
    url: str,
    screenshot_dir: str | Path,
    *,
    interaction_fn=None,
    channels: tuple[Optional[str], ...] = ("msedge", "chrome", None),
) -> dict:
    """
    Open the real running app in headless Playwright, check console/page errors,
    desktop (1280x800) & mobile (390x844) horizontal overflow, basic accessibility,
    run optional real DOM interaction checks, and capture real PNG screenshots.
    """
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        return {"ok": False, "inspected": False, "error": f"Playwright unavailable: {e}"}

    sdir = Path(screenshot_dir).resolve()
    sdir.mkdir(parents=True, exist_ok=True)
    console_errors: list[str] = []
    page_errors: list[str] = []
    screenshots: list[str] = []
    viewports = [("desktop", 1280, 800), ("mobile", 390, 844)]
    overflow: dict[str, bool] = {}
    a11y_issues: list[str] = []
    interaction_result: dict = {"executed": False}

    launch_err = ""
    with sync_playwright() as p:
        browser = None
        used_channel = None
        for ch in channels:
            try:
                browser = p.chromium.launch(headless=True, **({"channel": ch} if ch else {}))
                used_channel = ch or "chromium"
                break
            except Exception as e:
                launch_err = str(e).splitlines()[0][:180]
                continue
        if browser is None:
            return {"ok": False, "inspected": False, "error": f"No Playwright browser available: {launch_err}"}

        try:
            for label, vw, vh in viewports:
                page = browser.new_page(viewport={"width": vw, "height": vh})
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.goto(url, wait_until="networkidle", timeout=15000)

                ov = page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth + 1")
                overflow[label] = bool(ov)

                if label == "desktop":
                    a11y = page.evaluate("""() => {
                        const issues = [];
                        if (!document.documentElement.lang) issues.push('missing <html lang>');
                        if (!document.title || !document.title.trim()) issues.push('missing <title>');
                        document.querySelectorAll('img:not([alt])').forEach(() => issues.push('img missing alt'));
                        document.querySelectorAll('button').forEach((b) => {
                            if (!b.innerText.trim() && !b.getAttribute('aria-label')) issues.push('unlabeled button');
                        });
                        return issues;
                    }""")
                    a11y_issues = list(a11y or [])
                    if interaction_fn is not None:
                        try:
                            interaction_result = {"executed": True, **(interaction_fn(page) or {"ok": True})}
                        except Exception as e:
                            interaction_result = {"executed": True, "ok": False, "error": str(e)}

                shot = sdir / f"{label}_{vw}x{vh}.png"
                page.screenshot(path=str(shot), full_page=True)
                screenshots.append(str(shot))
                page.close()
        finally:
            browser.close()

    no_overflow = not any(overflow.values())
    int_ok = (not interaction_result["executed"]) or bool(interaction_result.get("ok"))
    ok = (not console_errors) and (not page_errors) and no_overflow and int_ok
    return {
        "ok": ok,
        "inspected": True,
        "browser": used_channel,
        "console_errors": console_errors,
        "page_errors": page_errors,
        "overflow": overflow,
        "a11y_issues": a11y_issues,
        "interaction": interaction_result,
        "screenshots": screenshots,
    }


def _ast_python_security_findings(rel: str, code: str) -> list[dict]:
    """Use Python AST to detect real unsafe calls without flagging comments/docstrings."""
    import ast
    out: list[dict] = []
    try:
        tree = ast.parse(code, filename=rel)
    except SyntaxError:
        return out
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        # Detect real `shell=True` keyword argument on calls
        for kw in node.keywords:
            if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                out.append({
                    "severity": "high",
                    "area": "security",
                    "file": rel,
                    "line": getattr(node, "lineno", 0),
                    "detail": "Unsafe shell=True keyword argument detected in call.",
                })
        # Detect real eval(...) / exec(...) calls
        if isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec"):
            out.append({
                "severity": "medium",
                "area": "security",
                "file": rel,
                "line": getattr(node, "lineno", 0),
                "detail": f"Unsafe {node.func.id}() call detected.",
            })
    return out


def review_code_and_ui(
    written_files: dict[str, str],
    api_report: Optional[dict] = None,
    browser_report: Optional[dict] = None,
) -> dict:
    """Separate critical code & UI reviewer stage returning structured findings."""
    findings: list[dict] = []
    leaks = has_secret_leak(written_files)
    for f in leaks:
        findings.append({"severity": "critical", "area": "security", "file": f, "detail": "Possible hardcoded secret detected."})

    for rel, code in (written_files or {}).items():
        if str(rel).endswith(".py"):
            findings.extend(_ast_python_security_findings(rel, code))
        else:
            # Strip single-line JS/TS comments before regex fallback
            stripped = re.sub(r"//.*", "", str(code or ""))
            if re.search(r"\beval\s*\(", stripped):
                findings.append({"severity": "medium", "area": "security", "file": rel, "detail": "Avoid eval() on untrusted input."})

    if api_report is not None and not api_report.get("ok"):
        findings.append({"severity": "critical", "area": "api", "file": "backend", "detail": f"API checks failed ({api_report.get('passed')}/{api_report.get('total')})."})

    if browser_report is not None:
        if not browser_report.get("inspected"):
            findings.append({"severity": "high", "area": "ui", "file": "frontend", "detail": "UI was not visually inspected."})
        else:
            for e in browser_report.get("console_errors") or []:
                findings.append({"severity": "high", "area": "ui_console", "file": "frontend", "detail": str(e)[:180]})
            for vp, has_ov in (browser_report.get("overflow") or {}).items():
                if has_ov:
                    findings.append({"severity": "medium", "area": "responsive", "file": "frontend", "detail": f"Horizontal overflow on {vp} viewport."})
            for a in browser_report.get("a11y_issues") or []:
                findings.append({"severity": "low", "area": "a11y", "file": "frontend", "detail": a})
            inter = browser_report.get("interaction") or {}
            if inter.get("executed") and not inter.get("ok"):
                findings.append({"severity": "critical", "area": "interaction", "file": "frontend", "detail": str(inter.get("error") or "Interaction test failed.")})

    blocking = [f for f in findings if f["severity"] in ("critical", "high")]
    return {
        "verdict": "PASS" if len(blocking) == 0 else "NEEDS_FIX",
        "finding_count": len(findings),
        "blocking_count": len(blocking),
        "findings": findings,
    }
