"""
actions/offline_tools.py — Tool interface for MIKEY's Offline Mode tools.
"""
from __future__ import annotations

from core import outcome
from core.offline_tools import (
    add_reminder,
    complete_reminder,
    create_note,
    delete_note,
    list_local_files,
    list_notes,
    list_reminders,
    open_windows_setting,
    read_local_file,
    write_local_file,
)


def offline_tools_action(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = parameters or {}
        action = str(p.get("action") or "list_notes").strip().lower()

        if action == "create_note":
            res = create_note(str(p.get("title") or ""), str(p.get("content") or ""))
        elif action == "list_notes":
            res = list_notes(str(p.get("query") or ""))
        elif action == "delete_note":
            res = delete_note(str(p.get("id") or ""))
        elif action == "add_reminder":
            res = add_reminder(str(p.get("text") or ""), str(p.get("due_at") or ""))
        elif action == "list_reminders":
            res = list_reminders(bool(p.get("include_done", False)))
        elif action == "complete_reminder":
            res = complete_reminder(str(p.get("id") or ""))
        elif action == "list_files":
            res = list_local_files(str(p.get("path") or ""))
        elif action == "read_file":
            res = read_local_file(str(p.get("path") or ""))
        elif action == "write_file":
            res = write_local_file(str(p.get("path") or ""), str(p.get("content") or ""))
        elif action == "open_setting":
            res = open_windows_setting(str(p.get("section") or "settings"))
        else:
            return outcome.failed("offline_tools", f"Unknown action: {action}")

        if res.get("ok"):
            return outcome.done("offline_tools", **res)
        return outcome.failed("offline_tools", str(res.get("error") or "failed"))
    except Exception as e:
        return outcome.failed("offline_tools", f"Offline tool error: {e}")


TOOL = {
    "name": "offline_tools",
    "description": (
        "Works 100% offline: local notes (create/list/delete), local reminders "
        "(add/list/complete), workspace-scoped local file management, and safe "
        "Windows settings shortcuts."
    ),
    "brief": "Offline notes, reminders, local files, and Windows settings.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "create_note | list_notes | delete_note | add_reminder | list_reminders | complete_reminder | list_files | read_file | write_file | open_setting"},
            "title": {"type": "STRING"},
            "content": {"type": "STRING"},
            "query": {"type": "STRING"},
            "id": {"type": "STRING"},
            "text": {"type": "STRING"},
            "due_at": {"type": "STRING"},
            "path": {"type": "STRING"},
            "section": {"type": "STRING"},
            "include_done": {"type": "BOOLEAN"},
        },
        "required": ["action"],
    },
    "handler": offline_tools_action,
}
