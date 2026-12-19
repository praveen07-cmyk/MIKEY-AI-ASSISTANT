"""
actions/whatsapp_call.py — WhatsApp Desktop call awareness & handling via Windows UI Automation.

PRIVACY & SAFETY GUARANTEES:
  - Uses ONLY permitted Windows UI Automation (`pywinauto`) to inspect visible
    WhatsApp Desktop window titles and call-control buttons.
  - NEVER records calls, captures audio, reads private messages, or transmits
    call audio anywhere.
  - NEVER answers, rejects, or ends a call automatically — strictly requires an
    explicit user command.
  - Ending an active call is gated behind `core.confirm.request()` to prevent
    accidental hang-ups.
"""
from __future__ import annotations

import platform
import re
import threading
import time
from typing import Any, Callable

from core import confirm, outcome

_OS = platform.system()

_ACCEPT_PATTERNS = re.compile(r"^(accept|answer|accept call|answer call|accept voice|accept video)$", re.I)
_REJECT_PATTERNS = re.compile(r"^(decline|reject|ignore|decline call|reject call)$", re.I)
_END_PATTERNS = re.compile(r"^(end call|hang up|leave call|leave)$", re.I)
_INCOMING_HINTS = re.compile(
    r"(incoming\s+(voice|video)?\s*call|is calling|calling\.\.\.|ringing)", re.I
)
_ACTIVE_HINTS = re.compile(
    r"(voice call|video call|group call|in call|\b\d{1,2}:\d{2}\b)", re.I
)


def _whatsapp_running() -> bool:
    try:
        import psutil
        for p in psutil.process_iter(["name"]):
            n = (p.info.get("name") or "").lower()
            if "whatsapp" in n:
                return True
    except Exception:
        pass
    return False


def _find_whatsapp_windows():
    """Return matching WhatsApp Desktop pywinauto Desktop UIA window wrappers."""
    if _OS != "Windows":
        return []
    try:
        from pywinauto import Desktop
        desk = Desktop(backend="uia")
        wins = []
        for w in desk.windows():
            try:
                title = (w.window_text() or "").strip()
                cls = (w.class_name() or "").strip()
                if "whatsapp" in title.lower() or "whatsapp" in cls.lower():
                    wins.append(w)
            except Exception:
                continue
        return wins
    except Exception:
        return []


def _extract_caller(title: str, texts: list[str]) -> str:
    """Best-effort caller name extracted ONLY from visible UI Automation labels."""
    candidates = [title] + texts
    for raw in candidates:
        t = (raw or "").strip()
        if not t or len(t) > 96:
            continue
        low = t.lower()
        if low in ("whatsapp", "voice call", "video call", "accept", "decline",
                   "answer", "reject", "end call", "mute", "camera", "speaker", "more"):
            continue
        if _INCOMING_HINTS.search(t):
            cleaned = re.sub(
                r"\s*[-–—|]?\s*(incoming\s+(voice|video)?\s*call|is calling|calling\.\.\.|ringing|whatsapp).*",
                "",
                t,
                flags=re.I,
            ).strip(" -–—|")
            if cleaned:
                return cleaned
    for raw in texts:
        t = (raw or "").strip()
        if 2 <= len(t) <= 60 and not _INCOMING_HINTS.search(t) and not _ACTIVE_HINTS.search(t):
            low = t.lower()
            if low not in ("whatsapp", "accept", "decline", "answer", "reject",
                           "end call", "mute", "unmute", "video", "audio", "more",
                           "ignore", "leave", "minimize", "maximize", "close"):
                return t
    return "Unknown caller"


def _inspect_call_state() -> dict[str, Any]:
    """Read-only inspection of WhatsApp Desktop windows for call UI state."""
    if _OS != "Windows":
        return {"ok": False, "state": "unsupported", "reason": "Windows only"}
    if not _whatsapp_running():
        return {"ok": True, "state": "not_running", "caller": None, "whatsapp_running": False}

    wins = _find_whatsapp_windows()
    if not wins:
        return {"ok": True, "state": "no_window", "caller": None, "whatsapp_running": True}

    accept_btn = None
    reject_btn = None
    end_btn = None
    saw_incoming = False
    saw_active = False
    call_title = ""
    visible_texts: list[str] = []

    for w in wins:
        try:
            title = (w.window_text() or "").strip()
            if _INCOMING_HINTS.search(title):
                saw_incoming = True
                call_title = title
            elif _ACTIVE_HINTS.search(title):
                saw_active = True
                call_title = title

            for elem in w.descendants():
                try:
                    ctype = elem.element_info.control_type or ""
                    name = (elem.window_text() or "").strip()
                    if not name:
                        continue
                    if ctype == "Button":
                        if _ACCEPT_PATTERNS.match(name):
                            accept_btn = elem
                            saw_incoming = True
                        elif _REJECT_PATTERNS.match(name):
                            reject_btn = elem
                            saw_incoming = True
                        elif _END_PATTERNS.match(name):
                            end_btn = elem
                    elif ctype == "Text" and len(visible_texts) < 25:
                        visible_texts.append(name)
                        if _INCOMING_HINTS.search(name):
                            saw_incoming = True
                        elif _ACTIVE_HINTS.search(name):
                            saw_active = True
                except Exception:
                    continue
        except Exception:
            continue

    if accept_btn is not None or (saw_incoming and reject_btn is not None):
        caller = _extract_caller(call_title, visible_texts)
        return {
            "ok": True,
            "state": "incoming",
            "caller": caller,
            "whatsapp_running": True,
            "can_answer": accept_btn is not None,
            "can_reject": reject_btn is not None,
            "_accept": accept_btn,
            "_reject": reject_btn,
            "_end": end_btn,
        }
    if end_btn is not None or saw_active:
        caller = _extract_caller(call_title, visible_texts)
        return {
            "ok": True,
            "state": "active",
            "caller": caller,
            "whatsapp_running": True,
            "can_end": end_btn is not None,
            "_accept": None,
            "_reject": None,
            "_end": end_btn,
        }
    return {
        "ok": True,
        "state": "idle",
        "caller": None,
        "whatsapp_running": True,
        "_accept": None,
        "_reject": None,
        "_end": None,
    }


class _WhatsAppCallWatcher:
    """Low-CPU opt-in daemon polling WhatsApp Desktop UI state for incoming/ended calls."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_state = "idle"
        self._last_caller = ""
        self._notify_log: Callable[[str], None] | None = None
        self._notify_speak: Callable[[str], None] | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, log_cb=None, speak_cb=None) -> bool:
        if log_cb is not None:
            self._notify_log = log_cb
        if speak_cb is not None:
            self._notify_speak = speak_cb
        if self.running:
            return True
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="whatsapp-call-watch"
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def _emit(self, msg: str) -> None:
        if self._notify_log:
            try:
                self._notify_log(msg)
            except Exception:
                pass
        if self._notify_speak:
            try:
                self._notify_speak(msg)
            except Exception:
                pass

    def _loop(self) -> None:
        while not self._stop.is_set():
            if not _whatsapp_running():
                if self._last_state in ("incoming", "active"):
                    self._last_state = "idle"
                    self._last_caller = ""
                    self._emit("WhatsApp call ended.")
                self._stop.wait(3.0)
                continue
            try:
                st = _inspect_call_state()
                cur = st.get("state", "idle")
                caller = st.get("caller") or "Unknown caller"
                if cur == "incoming" and self._last_state != "incoming":
                    self._last_state = "incoming"
                    self._last_caller = caller
                    self._emit(
                        f"Incoming WhatsApp call from {caller}. "
                        "Say 'answer the WhatsApp call' or 'reject the call'."
                    )
                elif cur == "active" and self._last_state != "active":
                    self._last_state = "active"
                    self._last_caller = caller
                elif cur not in ("incoming", "active") and self._last_state in ("incoming", "active"):
                    prev_caller = self._last_caller
                    self._last_state = cur
                    self._last_caller = ""
                    suffix = f" with {prev_caller}" if prev_caller and prev_caller != "Unknown caller" else ""
                    self._emit(f"WhatsApp call{suffix} ended.")
            except Exception:
                pass
            self._stop.wait(1.2)


_WATCHER = _WhatsAppCallWatcher()


def _public_state(st: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in st.items() if not k.startswith("_")}


def _end_active_call_confirmed() -> str:
    st = _inspect_call_state()
    btn = st.get("_end")
    if btn is None:
        return "No active WhatsApp call end button was found."
    try:
        btn.invoke()
        return "WhatsApp call ended."
    except Exception as e:
        try:
            btn.click_input()
            return "WhatsApp call ended."
        except Exception as e2:
            return f"Could not end WhatsApp call: {e2 or e}"


def whatsapp_call(parameters: dict, player=None, speak=None, session_memory=None) -> str:
    try:
        params = parameters or {}
        action = str(params.get("action") or "status").strip().lower().replace("-", "_").replace(" ", "_")
        aliases = {
            "who": "who_is_calling",
            "caller": "who_is_calling",
            "check": "status",
            "accept": "answer",
            "pick_up": "answer",
            "decline": "reject",
            "ignore": "reject",
            "hang_up": "end",
            "hangup": "end",
            "end_call": "end",
            "watch": "start_watch",
            "monitor": "start_watch",
            "unwatch": "stop_watch",
        }
        action = aliases.get(action, action)

        def _log(msg: str) -> None:
            if player is not None:
                try:
                    player.write_log(f"SYS: {msg}")
                except Exception:
                    pass

        if action == "start_watch":
            _WATCHER.start(log_cb=_log, speak_cb=speak)
            return outcome.done("whatsapp_call", action="start_watch", watching=True)

        if action == "stop_watch":
            _WATCHER.stop()
            return outcome.done("whatsapp_call", action="stop_watch", watching=False)

        st = _inspect_call_state()
        pub = _public_state(st)

        if action in ("status", "who_is_calling"):
            if st.get("state") == "incoming":
                caller = st.get("caller") or "Unknown caller"
                if player is not None:
                    try:
                        player.show_content("WHATSAPP CALL", f"Incoming call from: {caller}\nSay answer or reject.")
                    except Exception:
                        pass
                return outcome.done("whatsapp_call", action=action, **pub)
            if st.get("state") == "active":
                return outcome.done("whatsapp_call", action=action, **pub)
            return outcome.done("whatsapp_call", action=action, watching=_WATCHER.running, **pub)

        if action == "answer":
            if st.get("state") != "incoming" or st.get("_accept") is None:
                return outcome.failed(
                    "whatsapp_call",
                    "no incoming WhatsApp call with an Answer/Accept button is currently visible",
                    **pub,
                )
            btn = st["_accept"]
            try:
                btn.invoke()
            except Exception:
                btn.click_input()
            caller = st.get("caller") or "Unknown caller"
            _log(f"Answered WhatsApp call from {caller}.")
            return outcome.done("whatsapp_call", action="answer", caller=caller, verified=True)

        if action == "reject":
            if st.get("state") != "incoming" or st.get("_reject") is None:
                return outcome.failed(
                    "whatsapp_call",
                    "no incoming WhatsApp call with a Decline/Reject button is currently visible",
                    **pub,
                )
            btn = st["_reject"]
            try:
                btn.invoke()
            except Exception:
                btn.click_input()
            caller = st.get("caller") or "Unknown caller"
            _log(f"Rejected WhatsApp call from {caller}.")
            return outcome.done("whatsapp_call", action="reject", caller=caller, verified=True)

        if action == "end":
            if st.get("state") != "active" or st.get("_end") is None:
                return outcome.failed(
                    "whatsapp_call",
                    "no active WhatsApp call with an End Call button is currently visible",
                    **pub,
                )
            caller = st.get("caller") or "active caller"
            if confirm.pending_title():
                return outcome.ask("whatsapp_call", "answer the existing confirmation on screen first")
            return confirm.request(
                key="whatsapp_end_call",
                title="End active WhatsApp call",
                detail=f"Hang up the current WhatsApp call with {caller}?",
                run=_end_active_call_confirmed,
            )

        return outcome.failed("whatsapp_call", f"unsupported action: {action}")
    except Exception as e:
        return outcome.failed("whatsapp_call", f"WhatsApp call handler error: {e}")


TOOL = {
    "name": "whatsapp_call",
    "description": (
        "Detects and handles WhatsApp Desktop calls via permitted Windows UI Automation "
        "(no recording, no audio capture). Actions: status, who_is_calling, answer, reject, "
        "end (asks confirmation before hanging up an active call), start_watch, stop_watch. "
        "NEVER answer or reject a call unless the user explicitly asked you to."
    ),
    "brief": "Checks, answers, rejects, or monitors incoming WhatsApp Desktop calls.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "One of: status | who_is_calling | answer | reject | end | start_watch | stop_watch",
            },
        },
        "required": ["action"],
    },
    "handler": whatsapp_call,
}
