"""
core/model_consensus.py — Evidence-First Multi-Model Consensus Engine.

Never trusts blind majority voting: scores candidate model responses using real
verification evidence (`core.accuracy_engine.verify_response` — Python AST,
JSON parsing, Privacy Shield, requirement alignment) and selects/synthesizes
the highest-evidence answer while flagging disagreements cleanly.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from core.accuracy_engine import verify_response


@dataclass
class ConsensusResult:
    selected_model: str
    selected_role: str
    answer: str
    confidence: float
    candidates_evaluated: int
    conflicts_detected: bool = False
    scores: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def reach_consensus(
    request: str,
    outputs: list[dict[str, Any]],
    *,
    require_sources: bool = False,
) -> ConsensusResult:
    """
    Evaluate independent specialist outputs by real verification evidence.
    Each item in `outputs` expects: {"model": str, "role": str, "text": str, "ok": bool}.
    """
    valid_items = [o for o in (outputs or []) if o.get("ok") and str(o.get("text") or "").strip()]
    if not valid_items:
        return ConsensusResult(
            selected_model="none",
            selected_role="none",
            answer="",
            confidence=0.0,
            candidates_evaluated=0,
            conflicts_detected=False,
            scores=[],
        )

    scored: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    for item in valid_items:
        txt = str(item.get("text") or "").strip()
        vr = verify_response(request, txt, require_sources=require_sources, skip_simple=False)
        # Strong bonus for verified valid code/JSON; penalty for syntax/privacy issues
        score = vr.score + (0.15 if vr.valid else -0.35)
        # Small bonus for concise non-empty substantive answers
        if 10 <= len(txt) <= 4000:
            score += 0.05
        entry = {
            "model": item.get("model", ""),
            "role": item.get("role", ""),
            "score": round(max(0.0, min(1.0, score)), 3),
            "valid": vr.valid,
            "issues": vr.issues,
        }
        scored.append((entry["score"], item, entry))

    scored.sort(key=lambda t: t[0], reverse=True)
    best_score, best_item, _ = scored[0]
    texts = {str(it.get("text") or "").strip()[:120].lower() for _, it, _ in scored}
    conflicts = len(texts) > 1 and (scored[0][0] - scored[-1][0]) >= 0.25

    return ConsensusResult(
        selected_model=str(best_item.get("model") or ""),
        selected_role=str(best_item.get("role") or ""),
        answer=str(best_item.get("text") or "").strip(),
        confidence=best_score,
        candidates_evaluated=len(scored),
        conflicts_detected=conflicts,
        scores=[e for _, _, e in scored],
    )
