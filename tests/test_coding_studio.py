"""
tests/test_coding_studio.py — End-to-End Tests for MIKEY Coding Studio.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import coding_studio as cs


def run_tests() -> int:
    passed = 0
    failed = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"[PASS] {name}")
        else:
            failed += 1
            print(f"[FAIL] {name}: {detail}")

    with tempfile.TemporaryDirectory() as td:
        web_dir = Path(td) / "web_proj"
        py_dir = Path(td) / "py_proj"

        # 1. Create real HTML web project
        r_web = cs.create_project(web_dir, name="StudioDemoWeb", template="html_web")
        check("project.create_html_web", r_web["ok"] and (web_dir / "index.html").is_file() and (web_dir / "styles.css").is_file() and (web_dir / "app.js").is_file(), str(r_web))

        # 2. Create real Python project & execute it
        r_py = cs.create_project(py_dir, name="StudioDemoPy", template="python_app")
        check("project.create_python_app", r_py["ok"] and (py_dir / "app.py").is_file(), str(r_py))

        run_ok = cs.run_workspace_command(py_dir, f'"{sys.executable}" app.py')
        check("exec.runs_python_app", run_ok["ok"] and "Hello, World" in run_ok["stdout"], str(run_ok))

        # 3. Sandbox path traversal blocked
        bad_read = cs.read_workspace_file(py_dir, "../../windows/win.ini")
        bad_write = cs.write_workspace_file(py_dir, "../escape.txt", "nope")
        check("security.blocks_path_traversal", not bad_read["ok"] and not bad_write["ok"])

        # 4. Destructive command blocked without approval
        bad_cmd = cs.run_workspace_command(py_dir, "rm -rf /important", owner_approved=False)
        check("security.blocks_destructive_cmd", not bad_cmd["ok"] and bad_cmd.get("decision") == "APPROVAL_REQUIRED", str(bad_cmd))

        # 5. Quality scan detects intentional syntax error -> passes after fix
        cs.write_workspace_file(py_dir, "broken.py", "def bad(:\n    pass\n")
        q_bad = cs.scan_workspace_quality(py_dir)
        check("quality.detects_syntax_error", not q_bad["ok"] and q_bad["issue_count"] >= 1, str(q_bad))

        cs.write_workspace_file(py_dir, "broken.py", "def fixed():\n    return 42\n")
        q_ok = cs.scan_workspace_quality(py_dir)
        check("quality.passes_after_fix", q_ok["ok"] and q_ok["issue_count"] == 0, str(q_ok))

        # 6. Secret scan catches exposed token
        cs.write_workspace_file(py_dir, "leak.py", "TOKEN = 'ghp_1234567890abcdefghijklmnop'\n")
        q_sec = cs.scan_workspace_quality(py_dir)
        check("security.detects_secret_leak", any(i["severity"] == "CRITICAL" for i in q_sec["issues"]), str(q_sec))
        (py_dir / "leak.py").unlink()

        # 7. Real local Git checkpoint works
        gc = cs.git_checkpoint(py_dir, "checkpoint: initial test commit")
        check("git.local_checkpoint_ok", gc["ok"] and gc.get("committed") is True, str(gc))

        # 8. Privacy Shield blocks financial data write
        ps_w = cs.write_workspace_file(py_dir, "notes.txt", "card 4111 1111 1111 1111 cvv 999")
        check("security.privacy_shield_blocks_write", not ps_w["ok"], str(ps_w))

    print(f"[SUMMARY] PASSED={passed} FAILED={failed} TOTAL={passed + failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run_tests())
