"""
core/github_manager.py — Real GitHub API & Intelligent Local Git Maintainer.

Connects to GitHub via official REST API v3 using a user-provided fine-grained
Personal Access Token stored via `memory/config_manager.py` (`github_token`) or
the `GITHUB_TOKEN` environment variable.

SECURITY & HONESTY RULES:
- Never exposes, logs, or returns tokens to the UI or model.
- Never fabricates fake repositories, issues, PRs, commits, or alerts.
- Refuses direct commits to protected branches (`main`/`master`/`production`/etc.)
  by default.
- Runs pre-commit checks for merge conflict markers and hardcoded secrets.
- Gates privileged write actions behind `core.owner_security` when configured.
- Destructive operations (force-push, branch/repo delete, protected merge,
  release publish) require explicit owner confirmation via `core.confirm`.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from core.project_intel import ProjectIndex

try:
    import httpx
    HAVE_HTTPX = True
except Exception:  # pragma: no cover
    httpx = None  # type: ignore[assignment]
    HAVE_HTTPX = False

GITHUB_API = "https://api.github.com"
PROTECTED_BRANCHES = frozenset({"main", "master", "prod", "production", "release"})

_CONFLICT_RE = re.compile(r"^(<{7}|={7}|>{7})", re.MULTILINE)
_SECRET_RE = re.compile(
    r"(?i)(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_\-]{25,}|"
    r"sk-[A-Za-z0-9_\-]{20,}|(api[_-]?key|secret|password|token)\s*=\s*['\"][A-Za-z0-9_\-]{12,}['\"])"
)


def _read_dotenv_token(name: str) -> str:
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


def _get_github_token() -> str:
    env_tok = str(os.environ.get("GITHUB_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    dotenv_tok = _read_dotenv_token("GITHUB_TOKEN")
    if dotenv_tok:
        return dotenv_tok
    try:
        from memory.config_manager import load_api_keys
        cfg = load_api_keys()
        tok = str(cfg.get("github_token") or "").strip()
        if tok:
            return tok
    except Exception:
        pass
    return ""


def _run_git(workspace: Path, *args: str, timeout: float = 8.0) -> tuple[bool, str]:
    if not shutil.which("git"):
        return False, "git is not installed in PATH."
    try:
        proc = subprocess.run(
            ["git", *args], cwd=str(workspace),
            capture_output=True, text=True, timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        return proc.returncode == 0, out
    except subprocess.TimeoutExpired:
        return False, "git command timed out."
    except Exception as e:
        return False, str(e)


class GitHubManager:
    """Real GitHub API client + safe local Git workflow & repo maintenance."""

    def __init__(self, workspace: Optional[str | Path] = None, owner_security=None):
        default_ws = Path(__file__).resolve().parent.parent
        self.workspace = Path(workspace).resolve() if workspace else default_ws
        self.owner_security = owner_security

    def set_workspace(self, workspace: str | Path) -> dict:
        p = Path(workspace).resolve()
        if not p.is_dir():
            return {"ok": False, "error": f"Workspace folder does not exist: {p}"}
        self.workspace = p
        return {"ok": True, "workspace": str(p)}

    def _check_owner_auth(self) -> Optional[str]:
        sec = self.owner_security
        if sec is not None and sec.is_locked():
            return "Access denied. Unlock MIKEY Owner Security before running privileged GitHub actions."
        return None

    def _headers(self) -> Optional[dict]:
        tok = _get_github_token()
        if not tok:
            return None
        return {
            "Authorization": f"Bearer {tok}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "MIKEY-AI-Assistant",
        }

    def _api_get(self, path: str, params: Optional[dict] = None) -> tuple[bool, object, str]:
        if not HAVE_HTTPX:
            return False, None, "httpx is required for GitHub API calls."
        hdrs = self._headers()
        if not hdrs:
            return False, None, "No GitHub token configured. Add a fine-grained PAT in GitHub Manager → Token Setup."
        try:
            with httpx.Client(timeout=15.0) as client:
                r = client.get(f"{GITHUB_API}{path}", headers=hdrs, params=params)
            if r.status_code == 401:
                return False, None, "GitHub authentication failed (401). Check your token."
            if r.status_code == 403:
                return False, None, "GitHub forbidden or rate-limited (403). Check token permissions."
            if r.status_code == 404:
                return False, None, f"GitHub resource not found (404): {path}"
            if r.status_code >= 400:
                return False, None, f"GitHub HTTP {r.status_code}"
            return True, r.json(), ""
        except Exception as e:
            return False, None, f"GitHub request error: {type(e).__name__}"

    def _api_post(self, path: str, payload: dict) -> tuple[bool, object, str]:
        denied = self._check_owner_auth()
        if denied:
            return False, None, denied
        if not HAVE_HTTPX:
            return False, None, "httpx is required for GitHub API calls."
        hdrs = self._headers()
        if not hdrs:
            return False, None, "No GitHub token configured."
        try:
            with httpx.Client(timeout=15.0) as client:
                r = client.post(f"{GITHUB_API}{path}", headers=hdrs, json=payload)
            if r.status_code >= 400:
                return False, None, f"GitHub HTTP {r.status_code}"
            return True, r.json(), ""
        except Exception as e:
            return False, None, f"GitHub request error: {type(e).__name__}"

    # ── Token Management (Never Logs/Returns Token Value) ────────────────────

    @staticmethod
    def is_token_configured() -> bool:
        return bool(_get_github_token())

    def save_token(self, token: str) -> dict:
        denied = self._check_owner_auth()
        if denied:
            return {"ok": False, "error": denied}
        try:
            from memory.config_manager import update_config
            update_config(github_token=(token or "").strip())
            return {"ok": True, "configured": bool((token or "").strip())}
        except Exception as e:
            return {"ok": False, "error": f"Failed to save token: {e}"}

    def remove_token(self) -> dict:
        return self.save_token("")

    # ── GitHub Account, Repositories & Health ────────────────────────────────

    def get_account_status(self) -> dict:
        if not self.is_token_configured():
            return {
                "connected": False,
                "status": "no_token",
                "message": "Not connected. Add a fine-grained GitHub Personal Access Token (never exposed).",
                "git_installed": bool(shutil.which("git")),
                "gh_cli": bool(shutil.which("gh")),
            }
        ok, data, err = self._api_get("/user")
        if not ok or not isinstance(data, dict):
            return {
                "connected": False,
                "status": "auth_error",
                "message": err,
                "git_installed": bool(shutil.which("git")),
                "gh_cli": bool(shutil.which("gh")),
            }
        return {
            "connected": True,
            "status": "connected",
            "login": data.get("login", ""),
            "name": data.get("name") or data.get("login", ""),
            "public_repos": data.get("public_repos", 0),
            "git_installed": bool(shutil.which("git")),
            "gh_cli": bool(shutil.which("gh")),
        }

    def list_repositories(self, limit: int = 30) -> dict:
        ok, data, err = self._api_get(
            "/user/repos",
            params={"sort": "updated", "per_page": max(1, min(100, limit))},
        )
        if not ok or not isinstance(data, list):
            return {"ok": False, "error": err, "repos": []}
        repos = [{
            "full_name": r.get("full_name", ""),
            "name": r.get("name", ""),
            "description": r.get("description") or "",
            "private": bool(r.get("private")),
            "default_branch": r.get("default_branch", "main"),
            "open_issues_count": r.get("open_issues_count", 0),
            "language": r.get("language") or "—",
            "updated_at": (r.get("updated_at") or "")[:10],
            "html_url": r.get("html_url", ""),
        } for r in data]
        return {"ok": True, "repos": repos}

    def get_repo_overview(self, full_name: str) -> dict:
        if "/" not in (full_name or ""):
            return {"ok": False, "error": "Repository name must be 'owner/repo'."}
        owner, repo = full_name.split("/", 1)
        base = f"/repos/{owner}/{repo}"

        ok_r, repo_info, err = self._api_get(base)
        if not ok_r or not isinstance(repo_info, dict):
            return {"ok": False, "error": err}

        _, branches, _ = self._api_get(f"{base}/branches", params={"per_page": 20})
        _, commits, _ = self._api_get(f"{base}/commits", params={"per_page": 10})
        _, issues, _ = self._api_get(f"{base}/issues", params={"state": "open", "per_page": 15})
        _, prs, _ = self._api_get(f"{base}/pulls", params={"state": "open", "per_page": 15})
        _, runs, _ = self._api_get(f"{base}/actions/runs", params={"per_page": 5})

        # Security alerts (only when token has security_events permission)
        ok_a, alerts, _ = self._api_get(f"{base}/dependabot/alerts", params={"state": "open", "per_page": 10})
        alert_count = len(alerts) if (ok_a and isinstance(alerts, list)) else None

        commit_list = []
        if isinstance(commits, list):
            for c in commits:
                msg = ((c.get("commit") or {}).get("message") or "").splitlines()[0]
                commit_list.append({
                    "sha": (c.get("sha") or "")[:7],
                    "message": msg[:100],
                    "author": ((c.get("commit") or {}).get("author") or {}).get("name", ""),
                })

        issue_list = []
        if isinstance(issues, list):
            for i in issues:
                if "pull_request" not in i:
                    issue_list.append({"number": i.get("number"), "title": i.get("title", "")[:100]})

        pr_list = []
        if isinstance(prs, list):
            for p in prs:
                pr_list.append({
                    "number": p.get("number"),
                    "title": p.get("title", "")[:100],
                    "head": ((p.get("head") or {}).get("ref") or ""),
                    "base": ((p.get("base") or {}).get("ref") or ""),
                })

        ci_runs = []
        if isinstance(runs, dict) and isinstance(runs.get("workflow_runs"), list):
            for w in runs["workflow_runs"][:5]:
                ci_runs.append({
                    "name": w.get("name", ""),
                    "status": w.get("conclusion") or w.get("status", ""),
                })

        return {
            "ok": True,
            "full_name": full_name,
            "default_branch": repo_info.get("default_branch", "main"),
            "description": repo_info.get("description") or "",
            "private": bool(repo_info.get("private")),
            "branches": [b.get("name", "") for b in branches] if isinstance(branches, list) else [],
            "commits": commit_list,
            "open_issues": issue_list,
            "open_prs": pr_list,
            "ci_runs": ci_runs,
            "security_alerts_open": alert_count,
        }

    def create_issue(self, full_name: str, title: str, body: str = "") -> dict:
        if "/" not in (full_name or ""):
            return {"ok": False, "error": "Repository must be 'owner/repo'."}
        if not (title or "").strip():
            return {"ok": False, "error": "Issue title is required."}
        ok, data, err = self._api_post(
            f"/repos/{full_name}/issues",
            {"title": title.strip(), "body": (body or "").strip()},
        )
        if not ok or not isinstance(data, dict):
            return {"ok": False, "error": err}
        return {"ok": True, "number": data.get("number"), "html_url": data.get("html_url", "")}

    def create_pull_request(
        self, full_name: str, title: str, head: str, base: str = "main", body: str = ""
    ) -> dict:
        if "/" not in (full_name or ""):
            return {"ok": False, "error": "Repository must be 'owner/repo'."}
        if not title.strip() or not head.strip():
            return {"ok": False, "error": "PR title and head branch are required."}
        ok, data, err = self._api_post(
            f"/repos/{full_name}/pulls",
            {"title": title.strip(), "head": head.strip(), "base": base.strip(), "body": body.strip()},
        )
        if not ok or not isinstance(data, dict):
            return {"ok": False, "error": err}
        return {"ok": True, "number": data.get("number"), "html_url": data.get("html_url", "")}

    # ── Local Git Workflow & AI Pre-Commit Code Review ───────────────────────

    def local_git_status(self) -> dict:
        ok_b, branch = _run_git(self.workspace, "rev-parse", "--abbrev-ref", "HEAD")
        if not ok_b:
            return {"ok": False, "is_repo": False, "error": branch or "Not a git repository."}
        ok_s, status = _run_git(self.workspace, "status", "--short")
        ok_l, log = _run_git(self.workspace, "log", "-n", "10", "--oneline")
        return {
            "ok": True,
            "is_repo": True,
            "branch": branch.strip(),
            "protected": branch.strip().lower() in PROTECTED_BRANCHES,
            "status_lines": [ln for ln in status.splitlines() if ln.strip()] if ok_s else [],
            "recent_commits": [ln for ln in log.splitlines() if ln.strip()] if ok_l else [],
        }

    def create_branch(self, branch_name: str) -> dict:
        denied = self._check_owner_auth()
        if denied:
            return {"ok": False, "error": denied}
        clean = re.sub(r"[^A-Za-z0-9._/\-]+", "-", (branch_name or "").strip()).strip("-/")
        if not clean:
            return {"ok": False, "error": "Invalid branch name."}
        if clean.lower() in PROTECTED_BRANCHES:
            return {"ok": False, "error": f"Refusing to create/overwrite protected branch '{clean}'."}
        ok, out = _run_git(self.workspace, "checkout", "-b", clean)
        return {"ok": ok, "branch": clean, "message": out}

    def review_changes(self) -> dict:
        """Inspect unstaged + staged diffs for conflicts, secrets, and commit type."""
        st = self.local_git_status()
        if not st.get("ok"):
            return st
        _, diff_u = _run_git(self.workspace, "diff")
        _, diff_s = _run_git(self.workspace, "diff", "--cached")
        combined = (diff_s + "\n" + diff_u).strip()

        findings = []
        # Check only added lines (starting with '+' and not '+++') PLUS untracked files
        added_lines = [
            ln[1:] for ln in combined.splitlines()
            if ln.startswith("+") and not ln.startswith("+++")
        ]
        ok_u, untracked = _run_git(self.workspace, "ls-files", "--others", "--exclude-standard")
        if ok_u and untracked:
            for rel in untracked.splitlines()[:40]:
                fp = self.workspace / rel.strip()
                if fp.is_file() and fp.stat().st_size <= 200_000:
                    try:
                        added_lines.extend(fp.read_text(encoding="utf-8", errors="ignore").splitlines())
                    except OSError:
                        pass
        added_text = "\n".join(added_lines)
        if _CONFLICT_RE.search(added_text):
            findings.append({"severity": "high", "issue": "Merge conflict markers detected in changes."})
        if _SECRET_RE.search(added_text):
            findings.append({"severity": "high", "issue": "Possible secret / API token detected in added lines."})

        suggested = self.suggest_conventional_commit(st["status_lines"])
        return {
            "ok": True,
            "branch": st["branch"],
            "protected": st["protected"],
            "changed_files": len(st["status_lines"]),
            "findings": findings,
            "safe_to_commit": not any(f["severity"] == "high" for f in findings),
            "suggested_commit": suggested,
            "diff_preview": combined[:3000],
        }

    @staticmethod
    def suggest_conventional_commit(status_lines: list[str]) -> str:
        joined = " ".join(status_lines).lower()
        if not status_lines:
            return "chore: no changes detected"
        if "readme" in joined or ".md" in joined:
            return "docs: update project documentation"
        if "test" in joined:
            return "test: add or update automated tests"
        if "fix" in joined or "security" in joined:
            return "fix: update security and reliability logic"
        return "feat: update project files"

    def safe_commit(self, message: str, allow_protected: bool = False) -> dict:
        denied = self._check_owner_auth()
        if denied:
            return {"ok": False, "error": denied}
        msg = (message or "").strip()
        if not msg:
            return {"ok": False, "error": "Commit message is required."}
        review = self.review_changes()
        if not review.get("ok"):
            return review
        if review["protected"] and not allow_protected:
            return {
                "ok": False,
                "error": f"Refusing direct commit on protected branch '{review['branch']}'. Create a feature branch first.",
            }
        if not review["safe_to_commit"]:
            return {
                "ok": False,
                "error": "Pre-commit review blocked commit due to high-severity findings.",
                "findings": review["findings"],
            }
        ok_a, out_a = _run_git(self.workspace, "add", "-A")
        if not ok_a:
            return {"ok": False, "error": out_a}
        ok_c, out_c = _run_git(self.workspace, "commit", "-m", msg)
        return {"ok": ok_c, "message": out_c, "branch": review["branch"]}

    # ── Automated Repository Maintenance & Release Notes ─────────────────────

    def analyze_maintenance(self) -> dict:
        """Evidence-based repository maintenance report (local workspace)."""
        idx = ProjectIndex(self.workspace)
        scan = idx.scan()
        checks = {
            "readme": (self.workspace / "readme.md").is_file() or (self.workspace / "README.md").is_file(),
            "license": (self.workspace / "LICENSE").is_file() or (self.workspace / "LICENSE.md").is_file(),
            "gitignore": (self.workspace / ".gitignore").is_file(),
            "requirements_or_pkg": (
                (self.workspace / "requirements.txt").is_file()
                or (self.workspace / "package.json").is_file()
                or (self.workspace / "pyproject.toml").is_file()
            ),
            "tests_present": any("test" in f.lower() for f in idx.files),
        }
        suggestions = []
        if not checks["readme"]:
            suggestions.append("Add a README.md documenting setup, architecture, and usage.")
        if not checks["license"]:
            suggestions.append("Add a LICENSE file for repository clarity.")
        if not checks["gitignore"]:
            suggestions.append("Add a .gitignore to prevent committing secrets, caches, or build artifacts.")
        if not checks["tests_present"]:
            suggestions.append("Add automated unit tests to protect core workflows.")
        if scan["security_findings"]:
            suggestions.append(f"Review {scan['security_findings']} static security finding(s).")
        if scan["health"]["reasons"]:
            suggestions.extend(f"Health: {r}" for r in scan["health"]["reasons"])

        return {
            "ok": True,
            "workspace": str(self.workspace),
            "health": scan["health"],
            "file_count": scan["file_count"],
            "total_lines": scan["total_lines"],
            "checks": checks,
            "suggestions": suggestions,
        }

    @staticmethod
    def generate_release_notes(commit_messages: list[str], version: str = "Unreleased") -> str:
        """Group commit messages into Conventional-Commit release notes."""
        buckets: dict[str, list[str]] = {
            "Features": [], "Fixes": [], "Refactors & Perf": [], "Docs & Tests": [], "Other": []
        }
        for raw in commit_messages:
            msg = re.sub(r"^[0-9a-f]{7,40}\s+", "", (raw or "").strip())
            if not msg:
                continue
            low = msg.lower()
            if low.startswith("feat"):
                buckets["Features"].append(msg)
            elif low.startswith("fix"):
                buckets["Fixes"].append(msg)
            elif low.startswith(("refactor", "perf")):
                buckets["Refactors & Perf"].append(msg)
            elif low.startswith(("docs", "test")):
                buckets["Docs & Tests"].append(msg)
            else:
                buckets["Other"].append(msg)

        lines = [f"## Release Notes — {version}", ""]
        for title, items in buckets.items():
            if items:
                lines.append(f"### {title}")
                lines.extend(f"- {item}" for item in items)
                lines.append("")
        return "\n".join(lines).strip()
