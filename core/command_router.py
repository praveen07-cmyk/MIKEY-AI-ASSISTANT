"""
core/command_router.py — Stage 4: Deterministic Intelligent Command Router.

Classifies English, Tamil, and Tanglish commands into 10 intent categories
without unnecessary AI API calls, routing simple commands directly to MIKEY's
existing local tools and flagging ambiguous/complex prompts for AI planning.

Reuses:
- `core.privacy_shield` (blocks sensitive financial data)
- `core.super_vision` (Emergency Stop check & Verified Action Ledger)
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Optional

INTENT_CATEGORIES: tuple[str, ...] = (
    "application_control",
    "music_control",
    "browser_control",
    "whatsapp_control",
    "desktop_awareness",
    "system_monitoring",
    "browser_search",
    "file_operations",
    "ai_development",
    "project_management",
    "memory_retrieval",
    "background_tasks",
    "system_troubleshooting",
    "self_development",
)

# Ordered deterministic rules (English + Tamil + Tanglish keywords)
_RULES: list[tuple[str, str, re.Pattern, bool]] = [
    (
        "self_development",
        "self_healing",
        re.compile(r"(?i)\b(self[- ]?heal|self[- ]?upgrade|self[- ]?develop|scan mikey|upgrade mikey|update mikey|repair mikey|mikey health)\b"),
        False,
    ),
    (
        "system_troubleshooting",
        "api_health_monitor",
        re.compile(r"(?i)\b(check (all )?(mikey )?apis?|api health|api status|diagnose|troubleshoot|why (is|did).+fail|error fix|connection fail)\b"),
        False,
    ),
    (
        "memory_retrieval",
        "task_memory",
        re.compile(r"(?i)\b(continue (my )?(previous|yesterday'?s?|last) project|resume (my )?task|remember|recall|previous task|last project|my notes?)\b|நினைவு|தொடர"),
        False,
    ),
    (
        "background_tasks",
        "background_tasks",
        re.compile(r"(?i)\b(background tasks?|scheduled tasks?|reminders?|routines?|pause task|resume task|cancel task|stop reminder)\b|நினைவூட்டல்"),
        False,
    ),
    (
        "project_management",
        "github_manager",
        re.compile(r"(?i)\b(git status|github|pull request|commit|branch|repo(sitory)?|merge|issue list)\b"),
        False,
    ),
    (
        "ai_development",
        "ai_dev_hub",
        re.compile(r"(?i)\b(fix (this |the )?(python |js |ts )?bug|build (a |the )?(website|app|api|dashboard)|write code|refactor|debug|generate tests?|code review|implement)\b|கோட்|பக்"),
        True,
    ),
    (
        "whatsapp_control",
        "send_message",
        re.compile(r"(?i)\b(send (a )?(whatsapp|wp|telegram|discord|signal) message|whatsapp message|message .+ on whatsapp|call .+ on whatsapp|whatsapp call|who is calling|answer (the )?call|reject (the )?call|end (the )?call)\b"),
        False,
    ),
    (
        "music_control",
        "music_control",
        re.compile(r"(?i)\b(play (song|music|track|artist|playlist)|pause music|resume music|stop music|next (song|track)|previous (song|track)|prev song|skip song|what('?s| is) playing|now playing|(increase|decrease|raise|lower|set) volume|volume (up|down)|mute( audio| sound)?|unmute( audio| sound)?)\b|பாட்டு|இசை"),
        False,
    ),
    (
        "desktop_awareness",
        "desktop_awareness",
        re.compile(r"(?i)\b(what (window|app) is open|active window|current window|currently focused|what am i looking at)\b"),
        False,
    ),
    (
        "browser_control",
        "browser_control",
        re.compile(r"(?i)\b(new tab|close tab|switch tab|scroll (up|down)|go back|go forward|refresh page|reload page|read (this |the )?page|summarize (this |the )?page|open (youtube|google|github|website))\b"),
        False,
    ),
    (
        "application_control",
        "super_vision",
        re.compile(r"(?i)^\s*(open|launch|start|find|locate|திற|ஆரம்பி)\s+(.+)$|\b(open|launch|find|locate)\s+(whatsapp|spotify|chrome|vs\s?code|visual studio code|ollama|notepad|calculator|calc|explorer|paint|settings|downloads|task manager)\b|\b(whatsapp|spotify|chrome|vs\s?code|visual studio code|ollama|notepad|calculator|calc|explorer|paint)\s+(open|launch|start)\b|\b(lock (the )?(laptop|pc|computer|screen))\b|திறக்க"),
        False,
    ),
    (
        "system_monitoring",
        "super_vision",
        re.compile(r"(?i)\b(check ram|ram usage|cpu usage|disk space|battery|system status|running processes?|active windows?|memory usage|super vision|gpu)\b|ரேம்|சிபியு|பேட்டரி"),
        False,
    ),
    (
        "file_operations",
        "file_controller",
        re.compile(r"(?i)\b(copy (the )?(file|folder|project)|move (the )?(file|folder)|read file|list files?|delete file|create folder|rename file|backup)\b|கோப்பு|நகலெடு"),
        False,
    ),
    (
        "browser_search",
        "web_search",
        re.compile(r"(?i)\b(search (for|google|web)|look up|google |latest news|weather|what is the weather|browse)\b|தேடு"),
        False,
    ),
]

# Known app extraction for natural Tanglish/English phrases
_APP_EXTRACT_RE = re.compile(
    r"(?i)\b(?:open|launch|start|find|locate|thira|thirakka)\s+([a-z0-9 ._-]+?)(?:\s+(?:app|please|bro|pa|now))?\s*$"
)


@dataclass
class RouteDecision:
    command: str
    intent: str
    tool: str
    target: str = ""
    confidence: float = 0.0
    needs_ai: bool = False
    needs_clarification: bool = False
    clarification_prompt: str = ""
    blocked: bool = False
    reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def route_command(command: str, *, log_ledger: bool = False) -> RouteDecision:
    """
    Deterministically classify a user command into one of MIKEY's 10 intent
    categories and target tool with zero unnecessary AI API calls.
    """
    raw = (command or "").strip()
    if not raw:
        return RouteDecision(
            command="",
            intent="unknown",
            tool="none",
            needs_clarification=True,
            clarification_prompt="Please tell me what you'd like MIKEY to do.",
            reason="Empty command.",
        )

    # Privacy Shield check first (zero financial data leakage)
    try:
        from core.privacy_shield import scan_text
        ps = scan_text(raw, source="command_router")
        if ps.blocked:
            dec = RouteDecision(
                command="[REDACTED_FINANCIAL_DATA]",
                intent="blocked",
                tool="privacy_shield",
                blocked=True,
                confidence=1.0,
                reason=ps.alert,
            )
            if log_ledger:
                from core.super_vision import record_action
                record_action(
                    command="[REDACTED_FINANCIAL_DATA]", action="command_router",
                    status="DENIED", verified=True, permission_decision="PRIVACY_SHIELD",
                    error=ps.alert,
                )
            return dec
    except Exception:
        pass

    # Check Emergency Stop
    try:
        from core.super_vision import is_emergency_stopped
        if is_emergency_stopped() and "resume" not in raw.lower():
            return RouteDecision(
                command=raw,
                intent="blocked",
                tool="emergency_stop",
                blocked=True,
                confidence=1.0,
                reason="MIKEY Emergency Stop is active. Click RESUME in Super Vision to continue.",
            )
    except Exception:
        pass

    # Tanglish shortcut normalization (lightweight, preserves original command)
    norm = raw.lower()
    norm = re.sub(r"\b(ram check pannu|ram evlo|ram paar)\b", "check ram", norm)
    norm = re.sub(r"\b(api check pannu|apis check pannu)\b", "check all mikey apis", norm)
    norm = re.sub(r"\b(thira|thirakka|open pannu)\b", "open", norm)

    for intent, tool, pattern, needs_ai in _RULES:
        m = pattern.search(norm) or pattern.search(raw)
        if m:
            target = ""
            if intent == "application_control":
                am = _APP_EXTRACT_RE.search(raw) or _APP_EXTRACT_RE.search(norm)
                if am:
                    target = am.group(1).strip()
                elif m.lastindex and m.group(m.lastindex):
                    target = m.group(m.lastindex).strip()
            dec = RouteDecision(
                command=raw,
                intent=intent,
                tool=tool,
                target=target,
                confidence=0.92 if not needs_ai else 0.85,
                needs_ai=needs_ai,
                reason=f"Matched deterministic rule for '{intent}' -> '{tool}'.",
            )
            if log_ledger:
                from core.super_vision import record_action
                record_action(
                    command=raw, action=f"route:{tool}", status="SUCCESS",
                    verified=True, detail=f"intent={intent} target={target}",
                )
            return dec

    # Ambiguous or open-ended prompt -> hand off to AI orchestrator (no fake success)
    return RouteDecision(
        command=raw,
        intent="general_ai",
        tool="model_orchestrator",
        confidence=0.4,
        needs_ai=True,
        reason="No deterministic local rule matched; requires AI reasoning/model orchestrator.",
    )
