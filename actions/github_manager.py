"""
actions/github_manager.py — Voice/tool interface for MIKEY's GitHub Manager.

Respects Owner Security and never exposes tokens or fabricates repo data.
"""
from __future__ import annotations

from core import outcome
from core.github_manager import GitHubManager


def _get_mgr(player) -> GitHubManager:
    sec = None
    if player is not None:
        win = getattr(player, "_win", None)
        sec = getattr(win, "owner_security", None)
        existing = getattr(win, "github_manager", None)
        if existing is not None:
            return existing
    return GitHubManager(owner_security=sec)


def github_manager_action(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = parameters or {}
        action = str(p.get("action") or "status").strip().lower()
        mgr = _get_mgr(player)

        if action == "status":
            st = mgr.get_account_status()
            return outcome.done("github_manager", action="status", **st)

        if action == "repos":
            res = mgr.list_repositories(20)
            if not res.get("ok"):
                return outcome.failed("github_manager", res.get("error", "failed"))
            return outcome.done("github_manager", action="repos", count=len(res["repos"]), repos=res["repos"])

        if action == "overview":
            full = str(p.get("repo") or "").strip()
            res = mgr.get_repo_overview(full)
            if not res.get("ok"):
                return outcome.failed("github_manager", res.get("error", "failed"))
            return outcome.done("github_manager", action="overview", **res)

        if action == "local_status":
            return outcome.done("github_manager", action="local_status", **mgr.local_git_status())

        if action == "review":
            return outcome.done("github_manager", action="review", **mgr.review_changes())

        if action == "create_branch":
            res = mgr.create_branch(str(p.get("branch") or ""))
            return outcome.done("github_manager", **res) if res.get("ok") else outcome.failed("github_manager", res.get("error", "failed"))

        if action == "commit":
            res = mgr.safe_commit(str(p.get("message") or ""))
            return outcome.done("github_manager", **res) if res.get("ok") else outcome.failed("github_manager", res.get("error", "failed"))

        if action == "maintenance":
            return outcome.done("github_manager", action="maintenance", **mgr.analyze_maintenance())

        if action == "release_notes":
            st = mgr.local_git_status()
            if not st.get("ok"):
                return outcome.failed("github_manager", st.get("error", "not a git repo"))
            notes = mgr.generate_release_notes(st["recent_commits"], version=str(p.get("version") or "Unreleased"))
            return outcome.done("github_manager", action="release_notes", notes=notes)

        if action == "create_issue":
            res = mgr.create_issue(str(p.get("repo") or ""), str(p.get("title") or ""), str(p.get("body") or ""))
            return outcome.done("github_manager", **res) if res.get("ok") else outcome.failed("github_manager", res.get("error", "failed"))

        if action == "create_pr":
            res = mgr.create_pull_request(
                str(p.get("repo") or ""), str(p.get("title") or ""),
                str(p.get("head") or ""), str(p.get("base") or "main"), str(p.get("body") or ""),
            )
            return outcome.done("github_manager", **res) if res.get("ok") else outcome.failed("github_manager", res.get("error", "failed"))

        return outcome.failed("github_manager", f"Unknown action: {action}")
    except Exception as e:
        return outcome.failed("github_manager", f"GitHub Manager error: {e}")


TOOL = {
    "name": "github_manager",
    "description": (
        "Manages authorized GitHub repositories and local Git workflows: account status, "
        "repos, repo overview, branch creation, pre-commit AI diff review, safe commits "
        "(blocks protected branches/secrets/conflicts), issues, PRs, maintenance reports, "
        "and release notes. Never exposes tokens or fabricates data."
    ),
    "brief": "Manages GitHub repos, local Git workflows, reviews, and maintenance.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "status | repos | overview | local_status | review | create_branch | commit | maintenance | release_notes | create_issue | create_pr"},
            "repo": {"type": "STRING", "description": "Repository in owner/repo format"},
            "branch": {"type": "STRING", "description": "Feature branch name"},
            "message": {"type": "STRING", "description": "Conventional commit message"},
            "title": {"type": "STRING", "description": "Issue or PR title"},
            "body": {"type": "STRING", "description": "Issue or PR body"},
            "head": {"type": "STRING", "description": "PR head branch"},
            "base": {"type": "STRING", "description": "PR base branch (default main)"},
            "version": {"type": "STRING", "description": "Version label for release notes"},
        },
        "required": ["action"],
    },
    "handler": github_manager_action,
}
