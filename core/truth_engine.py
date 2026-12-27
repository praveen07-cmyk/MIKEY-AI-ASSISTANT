"""
core/truth_engine.py — Stage 14: Mandatory Execution Truth & Evidence Layer.

Every tool execution produces a validated structured record:
  task_id, requested_command, selected_tool, execution_status,
  permission_decision, verification_status, evidence, error, timestamp

STRICT RULES:
- SUCCESS requires verifiable non-empty `evidence` (otherwise downgraded to UNVERIFIED).
- FAILED must include an `error` message.
- DENIED must identify the permission restriction.
- NOT_INSTALLED requires real app-discovery evidence.
- An AI model must NEVER override real tool execution status.
- Reuses `core.super_vision.record_action()` (Verified Action Ledger).
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Optional

ALLOWED_STATUSES: frozenset[str] = frozenset({
    "SUCCESS", "FAILED", "DENIED", "NOT_INSTALLED", "UNVERIFIED",
})


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class TruthRecord:
    task_id: str
    requested_command: str
    selected_tool: str
    execution_status: str
    permission_decision: str
    verification_status: str
    evidence: str
    error: str
    timestamp: str

    def to_dict(self) -> dict:
        return asdict(self)


def build_truth_record(
    *,
    requested_command: str,
    selected_tool: str,
    execution_status: str,
    permission_decision: str = "ALLOWED",
    evidence: str = "",
    error: str = "",
    task_id: str = "",
    persist_ledger: bool = True,
) -> TruthRecord:
    """
    Validate and build an honest structured execution record.
    Prevents claiming SUCCESS without real verifiable evidence.
    """
    st = (execution_status or "UNVERIFIED").strip().upper()
    if st not in ALLOWED_STATUSES:
        st = "UNVERIFIED"

    ev = (evidence or "").strip()
    err = (error or "").strip()
    perm = (permission_decision or "ALLOWED").strip().upper()

    # Enforce strict truth rules
    if st == "SUCCESS" and not ev:
        st = "UNVERIFIED"
        ver = "MISSING_EVIDENCE"
        err = err or "Execution reported SUCCESS without verifiable evidence; downgraded to UNVERIFIED."
    elif st == "SUCCESS":
        ver = "VERIFIED"
    elif st == "NOT_INSTALLED" and ev:
        ver = "VERIFIED_MISSING"
    elif st == "NOT_INSTALLED":
        st = "UNVERIFIED"
        ver = "MISSING_EVIDENCE"
        err = err or "NOT_INSTALLED requires real discovery evidence."
    elif st == "DENIED":
        ver = "BLOCKED_BY_POLICY"
        err = err or f"Action denied ({perm})."
    elif st == "FAILED":
        ver = "FAILED"
        err = err or "Action failed without detailed error message."
    else:
        ver = "UNVERIFIED"

    rec = TruthRecord(
        task_id=task_id.strip() or f"tr_{uuid.uuid4().hex[:8]}",
        requested_command=(requested_command or "")[:200],
        selected_tool=(selected_tool or "")[:80],
        execution_status=st,
        permission_decision=perm,
        verification_status=ver,
        evidence=ev[:300],
        error=err[:300],
        timestamp=_now(),
    )

    if persist_ledger:
        try:
            from core.super_vision import record_action
            record_action(
                command=rec.requested_command,
                action=rec.selected_tool,
                status=rec.execution_status,
                verified=rec.verification_status in ("VERIFIED", "VERIFIED_MISSING"),
                permission_decision=rec.permission_decision,
                error=rec.error,
                detail=rec.evidence,
            )
        except Exception:
            pass

    return rec


def format_truthful_response(rec: TruthRecord) -> str:
    """Generate a deterministic, evidence-grounded reply no LLM can falsify."""
    if rec.execution_status == "SUCCESS":
        return f"[{rec.execution_status}] {rec.selected_tool} verified: {rec.evidence}"
    if rec.execution_status == "NOT_INSTALLED":
        return f"[NOT_INSTALLED] {rec.evidence}"
    if rec.execution_status == "DENIED":
        return f"[DENIED] {rec.error} (policy: {rec.permission_decision})"
    if rec.execution_status == "FAILED":
        return f"[FAILED] {rec.selected_tool}: {rec.error}"
    return f"[UNVERIFIED] {rec.selected_tool}: {rec.error or 'Result could not be independently verified.'}"
