"""
tests/test_coding_studio_v2.py — Comprehensive Tests for Coding Studio 2.0.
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
        root = Path(td)

        # 1. Multi-file changeset: create, modify, diff, rollback
        c1 = cs.FileChange(path="calc.py", operation="create", proposed_content="def add(a, b):\n    return a + b\n", summary="Create calc")
        c2 = cs.FileChange(path="meta.json", operation="create", proposed_content='{"version": 1}', summary="Create meta")
        res = cs.apply_changeset(root, [c1, c2])
        check("changeset.apply_multi_file", res["ok"] and (root / "calc.py").is_file() and (root / "meta.json").is_file(), str(res))

        old_h = cs._sha256_text((root / "calc.py").read_text(encoding="utf-8"))
        # Stale hash conflict detection
        stale = cs.FileChange(path="calc.py", operation="modify", original_hash="deadbeef", proposed_content="x = 1\n")
        v_stale = cs.validate_changeset(root, [stale])
        check("changeset.detects_stale_hash", not v_stale["ok"] and stale.validation_status == "STALE_HASH", str(v_stale))

        # Valid modify + diff + rollback
        mod = cs.FileChange(path="calc.py", operation="modify", original_hash=old_h, proposed_content="def add(a, b):\n    return a + b + 0\n")
        res_mod = cs.apply_changeset(root, [mod])
        check("changeset.diff_and_modify", res_mod["ok"] and "+    return a + b + 0" in res_mod["diffs"][0]["diff"])
        cs.revert_snapshot(root, res_mod["snapshot"])
        check("changeset.rollback_restores", "return a + b\n" in (root / "calc.py").read_text(encoding="utf-8"))

        # Path traversal blocked in changeset
        esc = cs.FileChange(path="../evil.py", operation="create", proposed_content="x = 1\n")
        check("changeset.blocks_path_traversal", not cs.validate_changeset(root, [esc])["ok"])

        # 2. Bounded Self-Repair Loop
        buggy = root / "buggy.py"
        buggy.write_text("assert 1 == 2\n", encoding="utf-8")
        def _fixer(err: str, attempt: int) -> bool:
            if attempt == 1:
                buggy.write_text("assert 1 == 1\nprint('FIXED')\n", encoding="utf-8")
                return True
            return False
        rep = cs.run_self_repair_loop(root, f'"{sys.executable}" buggy.py', _fixer, max_attempts=3)
        check("repair.fixes_and_verifies", rep["ok"] and rep["attempts"] == 2 and rep["status"] == "PASSED", str(rep))

        # Repeated identical failure stops loop safely
        always_bad = root / "bad.py"
        always_bad.write_text("raise ValueError('same')\n", encoding="utf-8")
        rep_stop = cs.run_self_repair_loop(root, f'"{sys.executable}" bad.py', lambda e, a: True, max_attempts=5)
        check("repair.stops_on_repeated_error", not rep_stop["ok"] and rep_stop["status"] == "STOPPED_REPEATED_ERROR", str(rep_stop))

        # 3. Project Generator: React + Vite, Next.js, Full-stack React + FastAPI
        r_react = cs.create_project(root / "react_app", name="ReactDemo", template="react_vite")
        check("template.react_vite", r_react["ok"] and (root / "react_app" / "src" / "App.jsx").is_file() and (root / "react_app" / ".env.example").is_file())
        r_next = cs.create_project(root / "next_app", name="NextDemo", template="nextjs")
        check("template.nextjs", r_next["ok"] and (root / "next_app" / "app" / "page.tsx").is_file() and (root / "next_app" / "next.config.ts").is_file())
        r_fs = cs.create_project(root / "fs_app", name="FSDemo", template="fullstack_react_fastapi")
        check("template.fullstack", r_fs["ok"] and (root / "fs_app" / "backend" / "main.py").is_file() and (root / "fs_app" / "frontend" / "src" / "App.jsx").is_file())

        # 4. Incremental AST Project Context Indexer
        cs.write_workspace_file(root, ".env", "OPENAI_API_KEY=secret\n")
        idx = cs.ProjectIndex(root)
        b1 = idx.build_incremental()
        check("index.builds_and_excludes_env", b1["ok"] and ".env" not in idx.entries and "calc.py" in idx.entries, str(b1))
        b2 = idx.build_incremental()
        check("index.incremental_skips_unchanged", b2["updated"] == 0 and b2["unchanged"] >= 1, str(b2))
        hits = idx.retrieve_context("add function calc")
        check("index.retrieves_relevant_symbol", len(hits) >= 1 and hits[0]["path"] == "calc.py", str(hits))

        # 5. Localhost Preview Server + Real Playwright Browser Smoke Test
        web = root / "web_smoke"
        cs.create_project(web, name="SmokeWeb", template="html_web")
        srv = cs.start_static_preview(web)
        check("preview.starts_localhost", srv["ok"] and srv["url"].startswith("http://127.0.0.1:"))
        try:
            shot = root / "smoke.png"
            bt = cs.run_browser_smoke_test(srv["url"], screenshot_path=shot)
            check("browser.playwright_smoke_pass", bt["ok"] and bt.get("title") == "SmokeWeb" and shot.is_file(), str(bt))
        finally:
            cs.stop_static_preview(srv)

        # Restrict browser testing to localhost only
        bt_ext = cs.run_browser_smoke_test("https://example.com")
        check("browser.blocks_external_url", not bt_ext["ok"])

    print(f"[SUMMARY] PASSED={passed} FAILED={failed} TOTAL={passed + failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(run_tests())
