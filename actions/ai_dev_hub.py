"""
actions/ai_dev_hub.py — Voice/tool interface to MIKEY's AI Dev Hub & Project Intel.

Supports: status | scan | search | run_task | handoff_antigravity | modes.
Respects Owner Security (`core.owner_security`) for all privileged operations.
"""
from __future__ import annotations

from core import outcome
from core.ai_dev_hub import AIDevHub, TASK_MODES


def _get_hub(player) -> AIDevHub:
    sec = None
    if player is not None:
        win = getattr(player, "_win", None)
        sec = getattr(win, "owner_security", None)
        existing = getattr(win, "ai_dev_hub", None)
        if existing is not None:
            return existing
    return AIDevHub(owner_security=sec)


def ai_dev_hub_action(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = parameters or {}
        action = str(p.get("action") or "status").strip().lower()
        hub = _get_hub(player)

        if action == "modes":
            return outcome.done(
                "ai_dev_hub",
                modes={k: v["label"] for k, v in TASK_MODES.items()},
            )

        if action == "status":
            items = hub.get_integrations_status()
            summary = "\n".join(f"{i['name']}: {i['status'].upper()} ({i['detail']})" for i in items)
            if player is not None:
                try:
                    player.show_content("AI DEV HUB STATUS", summary)
                except Exception:
                    pass
            return outcome.done("ai_dev_hub", action="status", integrations=len(items))

        if action == "scan":
            res = hub.scan_project()
            if not res.get("ok"):
                return outcome.failed("ai_dev_hub", res.get("error", "scan failed"))
            h = res["health"]
            if player is not None:
                try:
                    player.show_content(
                        "PROJECT HEALTH",
                        f"Score: {h['score']}/100 ({h['grade']})\n"
                        f"Files: {res['file_count']} | Lines: {res['total_lines']:,}\n"
                        f"Syntax errors: {res['syntax_errors']} | Security findings: {res['security_findings']}",
                    )
                except Exception:
                    pass
            return outcome.done("ai_dev_hub", action="scan", health=h, files=res["file_count"])

        if action == "search":
            q = str(p.get("query") or "").strip()
            hits = hub.search_project(q, limit=8)
            return outcome.done("ai_dev_hub", action="search", query=q, hits=hits)

        if action == "handoff_antigravity":
            title = str(p.get("title") or "MIKEY Dev Task").strip()
            desc = str(p.get("task") or p.get("query") or "").strip()
            mode = str(p.get("mode") or "ai_developer").strip()
            if not desc:
                return outcome.failed("ai_dev_hub", "Task description is required.")
            res = hub.handoff_to_antigravity(title, desc, mode=mode)
            if not res.get("ok"):
                return outcome.failed("ai_dev_hub", res.get("error", "handoff failed"))
            return outcome.done("ai_dev_hub", action="handoff_antigravity", **res)

        if action == "run_task":
            task = str(p.get("task") or p.get("query") or "").strip()
            mode = str(p.get("mode") or "ai_developer").strip()
            res = hub.run_task(task, mode=mode)
            if not res.ok:
                return outcome.failed("ai_dev_hub", res.error)
            if player is not None:
                try:
                    player.show_content(f"AI DEV · {mode.upper()}", res.output[:4000])
                except Exception:
                    pass
            return outcome.done("ai_dev_hub", action="run_task", provider=res.provider, output=res.output[:1200])

        return outcome.failed("ai_dev_hub", f"Unknown action: {action}")
    except Exception as e:
        return outcome.failed("ai_dev_hub", f"AI Dev Hub error: {e}")


TOOL = {
    "name": "ai_dev_hub",
    "description": (
        "Coordinates MIKEY's multi-tool AI Development Hub, Antigravity workspace bridge, "
        "10 task modes, and local project intelligence (AST index, health score, search, "
        "security scan). Actions: status | modes | scan | search | run_task | handoff_antigravity."
    ),
    "brief": "Runs AI Dev Hub orchestration, project intel, or Antigravity handoffs.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "status | modes | scan | search | run_task | handoff_antigravity"},
            "mode": {"type": "STRING", "description": "Task mode (e.g. ai_developer, mastermind, debugging, research, security_audit)"},
            "task": {"type": "STRING", "description": "Task prompt or Antigravity instructions"},
            "title": {"type": "STRING", "description": "Short task title for Antigravity handoff"},
            "query": {"type": "STRING", "description": "Search query for project semantic search"},
        },
        "required": ["action"],
    },
    "handler": ai_dev_hub_action,
}
