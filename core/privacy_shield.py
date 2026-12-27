"""
core/privacy_shield.py — Zero Financial Data Access & Local Privacy Shield.

Enforces privacy at the application architecture level — NOT merely via prompt
instructions. All scanning and redaction happen 100% locally in memory.

Detected sensitive financial information is:
- NEVER read from flagged banking/payment files
- NEVER stored in long-term memory
- NEVER written to logs or debug output
- NEVER sent to AI models, APIs, plugins, or external services

Alert message (required verbatim):
  Privacy Shield Activated.
  Mikey has detected potentially sensitive financial information.
  This content will not be read, stored, or transmitted.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

PRIVACY_ALERT = (
    "Privacy Shield Activated.\n"
    "Mikey has detected potentially sensitive financial information.\n"
    "This content will not be read, stored, or transmitted."
)

REDACTION_TOKEN = "[REDACTED_FINANCIAL_DATA]"

# ── Sensitive Financial Pattern Detectors ────────────────────────────────────

# Candidate card number (13-19 digits, optional spaces/hyphens) validated via Luhn!
_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")

_LABELED_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("cvv_cvc", re.compile(
        r"(?i)\b(?:cvv2?|cvc2?|csc|security\s*code)\s*(?:is|:|=|-|\s)\s*\d{3,4}\b"
    )),
    ("upi_pin", re.compile(
        r"(?i)\b(?:upi\s*pin|atm\s*pin|card\s*pin|tpin|mpin|bank\s*pin)\s*(?:is|:|=|-|\s)\s*\d{4,6}\b"
    )),
    ("banking_otp", re.compile(
        r"(?i)\b(?:bank(?:ing)?\s*otp|payment\s*otp|transaction\s*otp|upi\s*otp|otp\s*for\s*(?:bank|payment|upi|card|transaction)|otp)\s*(?:is|:|=|-|\s)\s*\d{4,8}\b"
    )),
    ("bank_account", re.compile(
        r"(?i)\b(?:bank\s*account|account\s*(?:no|num|number)|a/c\s*(?:no|num)?|acct\s*(?:no|num)?|iban)\s*(?:is|:|=|-|\s)\s*[A-Z0-9\- ]{9,34}\b"
    )),
    ("ifsc_code", re.compile(
        r"(?i)\bifsc\s*(?:code)?\s*(?:is|:|=|-|\s)\s*[A-Z]{4}0[A-Z0-9]{6}\b"
    )),
    ("net_banking_cred", re.compile(
        r"(?i)\b(?:net\s*banking|internet\s*banking|bank\s*login|payment\s*gateway|wallet\s*password|upi\s*password)\s*(?:password|passcode|pwd|key|secret|login|pin)\s*(?:is|:|=|-|\s)\s*\S{4,64}"
    )),
    ("upi_id_with_pin", re.compile(
        r"(?i)\b[A-Za-z0-9.\-_]{2,64}@(?:okhdfcbank|okaxis|oksbi|okicici|ybl|ibl|axl|paytm|upi|apl)\b"
    )),
]

# Filenames / folder names that indicate sensitive financial documents.
_SENSITIVE_PATH_TOKENS = (
    "bank_statement", "bankstatement", "bank_details", "bank_login",
    "netbanking", "net_banking", "credit_card", "creditcard",
    "debit_card", "debitcard", "upi_pin", "atm_pin", "cvv",
    "payment_screenshot", "transaction_receipt", "banking_otp",
    "passbook", "cheque", "checkbook", "wallet_backup", "seed_phrase",
    "recovery_phrase", "banking_credentials", "payment_credentials",
)

_SENSITIVE_FOLDER_NAMES = frozenset({
    "banking", "bank_statements", "bank_docs", "credit_cards",
    "debit_cards", "financial_secrets", "payment_passwords",
    "wallet_keys", "upi_details",
})


def _luhn_valid(digits: str) -> bool:
    """Return True if a 13-19 digit string passes the Luhn card checksum."""
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    # Reject obviously trivial all-same-digit sequences like 0000000000000000
    if len(set(digits)) == 1:
        return False
    total = 0
    rev = digits[::-1]
    for i, ch in enumerate(rev):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return (total % 10) == 0


@dataclass
class ShieldResult:
    blocked: bool
    categories: list[str] = field(default_factory=list)
    redacted_text: str = ""
    alert: str = ""


# Privacy-safe event log (records ONLY timestamp, source, category — NEVER values!)
_events: deque[dict] = deque(maxlen=100)
_events_lock = threading.Lock()
_alert_cb: Optional[Callable[[str, list[str]], None]] = None


def bind_alert_callback(cb: Optional[Callable[[str, list[str]], None]]) -> None:
    """Optionally bind a UI/log notification callback."""
    global _alert_cb
    _alert_cb = cb


def _record_event(source: str, categories: list[str]) -> None:
    with _events_lock:
        _events.append({
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "source": source,
            "categories": list(sorted(set(categories))),
        })
    if _alert_cb is not None:
        try:
            _alert_cb(PRIVACY_ALERT, list(sorted(set(categories))))
        except Exception:
            pass


def get_blocked_events(limit: int = 20) -> list[dict]:
    """Return privacy-safe audit events (never contains sensitive values)."""
    with _events_lock:
        return list(_events)[-limit:]


def scan_text(text: str, source: str = "generic", notify: bool = True) -> ShieldResult:
    """Scan text locally for sensitive financial patterns and redact matches."""
    if not text or not isinstance(text, str):
        return ShieldResult(blocked=False, redacted_text=text or "")

    found: list[str] = []
    redacted = text

    # 1. Luhn-validated payment card numbers
    def _replace_card(match: re.Match) -> str:
        raw = match.group(0)
        digits = re.sub(r"\D", "", raw)
        if _luhn_valid(digits):
            found.append("payment_card_number")
            return REDACTION_TOKEN
        return raw

    redacted = _CARD_CANDIDATE_RE.sub(_replace_card, redacted)

    # 2. Labeled financial secrets & identifiers
    for category, pat in _LABELED_PATTERNS:
        if pat.search(redacted):
            found.append(category)
            redacted = pat.sub(REDACTION_TOKEN, redacted)

    unique = list(dict.fromkeys(found))
    if unique:
        if notify:
            _record_event(source, unique)
        return ShieldResult(
            blocked=True,
            categories=unique,
            redacted_text=redacted,
            alert=PRIVACY_ALERT,
        )
    return ShieldResult(blocked=False, redacted_text=text)


def redact_for_log(text: str) -> str:
    """Always redact financial patterns before writing any log message."""
    return scan_text(str(text or ""), source="log", notify=False).redacted_text


def is_sensitive_path(path: str | Path, source: str = "file_access", notify: bool = True) -> ShieldResult:
    """Block proactive access to obvious banking/payment files or folders."""
    raw = str(path or "")
    low = raw.lower().replace("\\", "/")
    parts = [p for p in low.split("/") if p]
    name = parts[-1] if parts else ""

    hits: list[str] = []
    for folder in parts[:-1]:
        if folder in _SENSITIVE_FOLDER_NAMES:
            hits.append("sensitive_financial_folder")
            break
    for token in _SENSITIVE_PATH_TOKENS:
        if token in name:
            hits.append("sensitive_financial_file")
            break

    if hits:
        if notify:
            _record_event(source, hits)
        return ShieldResult(
            blocked=True,
            categories=hits,
            redacted_text=REDACTION_TOKEN,
            alert=PRIVACY_ALERT,
        )
    return ShieldResult(blocked=False, redacted_text=raw)


def sanitize_structure(obj: Any, source: str = "memory") -> tuple[Any, bool, list[str]]:
    """Recursively scan/redact dicts, lists, and strings without mutating input."""
    cats: list[str] = []
    blocked = False

    def _walk(val: Any) -> Any:
        nonlocal blocked
        if isinstance(val, str):
            res = scan_text(val, source=source, notify=False)
            if res.blocked:
                blocked = True
                cats.extend(res.categories)
                return res.redacted_text
            return val
        if isinstance(val, dict):
            return {k: _walk(v) for k, v in val.items()}
        if isinstance(val, list):
            return [_walk(v) for v in val]
        if isinstance(val, tuple):
            return tuple(_walk(v) for v in val)
        return val

    clean = _walk(obj)
    unique = list(dict.fromkeys(cats))
    if blocked:
        _record_event(source, unique)
    return clean, blocked, unique
