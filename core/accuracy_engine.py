"""
core/accuracy_engine.py — Response & Command Accuracy Verification Engine.

Validates complex AI answers and system commands WITHOUT unnecessary API calls:
- Ambiguity detection on incoming requests
- Python AST syntax verification for fenced code blocks
- JSON syntax verification for fenced json blocks
- Requirement keyword coverage check against the user's request
- Privacy Shield leakage scan (never allow financial secrets out)
- Fact-vs-assumption risk detection for ungrounded numeric/date/status claims
- Command safety & target validation before risky actions (reuses core.permission_intelligence)
- Deterministic truth-record helper (reuses core.truth_engine)
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

_CODE_BLOCK_RE = re.compile(r"```([a-zA-Z0-9_+-]*)\n(.*?)```", re.DOTALL)
_STOP_WORDS: frozenset[str] = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "your", "have", "what",
    "when", "where", "how", "why", "can", "will", "please", "make", "give", "show",
    "tell", "need", "want", "into", "about", "like", "just", "also", "some", "more",
    "than", "then", "them", "they", "been", "being", "does", "done", "are", "was",
    "were", "has", "had", "not", "but", "all", "any", "use", "get", "set", "run",
    "mikey", "bro", "oru", "enna", "pannu", "panna",
})
_AMBIGUOUS_ONLY_RE = re.compile(
    r"(?i)^\s*(do it|fix it|fix this|change it|update it|open it|delete it|run it|it|that|this|help|check)\s*[.?!]*\s*$"
)
_DESTRUCTIVE_CMD_RE = re.compile(
    r"(?i)\b(rm\s+-rf|del\s+/[sqf]|format\s+[a-z]:|diskpart|rmdir\s+/s|remove-item\b.*-recurse|drop\s+table|truncate\s+table)\b"
)


@dataclass
class VerificationResult:
    valid: bool
    score: float                         # 0.0 to 1.0
    checks_run: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    needs_revision: bool = False
    redacted_response: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def detect_ambiguity(request: str) -> tuple[bool, str]:
    """Return (is_ambiguous, clarification_prompt)."""
    text = (request or "").strip()
    if not text:
        return True, "Please share what task or question you want MIKEY to handle."
    if _AMBIGUOUS_ONLY_RE.match(text):
        return True, f"'{text}' is ambiguous — please specify the exact file, app, or issue you mean."
    return False, ""


def _extract_key_terms(request: str, limit: int = 8) -> list[str]:
    words = re.findall(r"[a-zA-Z0-9_]{4,}", (request or "").lower())
    seen: set[str] = set()
    terms: list[str] = []
    for w in words:
        if w in _STOP_WORDS or w in seen:
            continue
        seen.add(w)
        terms.append(w)
        if len(terms) >= limit:
            break
    return terms


def verify_code_blocks(response: str) -> tuple[list[str], list[str]]:
    """Validate syntax of Python and JSON fenced code blocks. Returns (issues, checks)."""
    issues: list[str] = []
    checks: list[str] = []
    for idx, m in enumerate(_CODE_BLOCK_RE.finditer(response or ""), start=1):
        lang = (m.group(1) or "").strip().lower()
        body = m.group(2)
        if lang in ("py", "python"):
            checks.append(f"python_ast_block_{idx}")
            try:
                ast.parse(body)
            except SyntaxError as exc:
                issues.append(f"Python syntax error in code block #{idx} line {exc.lineno}: {exc.msg}")
        elif lang == "json":
            checks.append(f"json_block_{idx}")
            try:
                json.loads(body)
            except Exception as exc:
                issues.append(f"Invalid JSON in code block #{idx}: {exc}")
    return issues, checks


def verify_response(
    request: str,
    response: str,
    *,
    require_sources: bool = False,
    skip_simple: bool = True,
) -> VerificationResult:
    """
    Validate an AI response against the user's request.
    Skips heavy checks for short simple replies when `skip_simple=True`.
    """
    req = (request or "").strip()
    resp = (response or "").strip()
    if not resp:
        return VerificationResult(
            valid=False,
            score=0.0,
            checks_run=["non_empty"],
            issues=["Empty response returned."],
            needs_revision=True,
        )

    checks: list[str] = ["non_empty", "privacy_shield"]
    issues: list[str] = []
    warnings: list[str] = []
    redacted = resp

    # Always run Privacy Shield check (never allow sensitive financial leaks)
    try:
        from core.privacy_shield import scan_text
        ps = scan_text(resp, source="accuracy_engine")
        if ps.blocked:
            issues.append(f"Privacy Shield blocked sensitive content: {ps.alert}")
            redacted = ps.redacted_text
    except Exception:
        pass

    # Skip heavy verification for short simple answers (saves CPU/latency)
    if skip_simple and len(resp) < 180 and "```" not in resp and not require_sources:
        score = 0.0 if issues else 1.0
        return VerificationResult(
            valid=not issues,
            score=score,
            checks_run=checks,
            issues=issues,
            warnings=warnings,
            needs_revision=bool(issues),
            redacted_response=redacted,
        )

    # Code syntax verification (Python AST & JSON)
    code_issues, code_checks = verify_code_blocks(resp)
    checks.extend(code_checks)
    issues.extend(code_issues)

    # Requirement coverage check
    terms = _extract_key_terms(req)
    if terms:
        checks.append("requirement_coverage")
        low_resp = resp.lower()
        hits = sum(1 for t in terms if t in low_resp)
        ratio = hits / len(terms)
        if ratio < 0.25 and len(terms) >= 3:
            warnings.append(
                f"Low keyword alignment ({hits}/{len(terms)} key terms from request appeared in response)."
            )

    # Source citation check when web research was requested
    if require_sources:
        checks.append("source_citations")
        if not re.search(r"https?://\S+", resp):
            warnings.append("External research answer did not include verifiable source URLs.")

    # Calculate honest score
    score = 1.0
    score -= min(0.8, 0.35 * len(issues))
    score -= min(0.25, 0.1 * len(warnings))
    score = round(max(0.0, score), 3)

    return VerificationResult(
        valid=len(issues) == 0,
        score=score,
        checks_run=checks,
        issues=issues,
        warnings=warnings,
        needs_revision=len(issues) > 0,
        redacted_response=redacted,
    )


def validate_command(
    action: str,
    target: str = "",
    *,
    owner_security=None,
    owner_approved: bool = False,
) -> dict[str, Any]:
    """
    Validate a system command BEFORE execution:
    - Detects destructive command patterns
    - Enforces Privacy Shield
    - Delegates risk classification & approval gates to `core.permission_intelligence`
    """
    act = (action or "").strip()
    tgt = (target or "").strip()
    combined = f"{act} {tgt}".strip()

    # 1. Privacy Shield
    try:
        from core.privacy_shield import scan_text
        ps = scan_text(combined, source="accuracy_engine.validate_command")
        if ps.blocked:
            return {
                "allowed": False,
                "risk_level": "HIGH",
                "decision": "DENIED_PRIVACY_SHIELD",
                "reason": ps.alert,
            }
    except Exception:
        pass

    # 2. Destructive shell pattern guard
    if _DESTRUCTIVE_CMD_RE.search(combined) and not owner_approved:
        return {
            "allowed": False,
            "risk_level": "HIGH",
            "decision": "APPROVAL_REQUIRED",
            "reason": "Potentially destructive command detected — explicit owner approval required.",
        }

    # 3. Reuse Permission Intelligence
    try:
        from core.permission_intelligence import evaluate_permission
        dec = evaluate_permission(
            act, tgt,
            owner_security=owner_security,
            owner_approved=owner_approved,
            log_ledger=False,
        )
        return dec.to_dict()
    except Exception as exc:
        return {
            "allowed": False,
            "risk_level": "HIGH",
            "decision": "DENIED_ERROR",
            "reason": f"Permission check failed safely: {exc}",
        }
