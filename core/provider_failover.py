"""
core/provider_failover.py — OpenRouter PRIMARY -> Gemini SECONDARY Failover Engine.

POLICY:
- OpenRouter (strictly verified FREE models, starting with
  `nvidia/nemotron-3.5-super-vl:free`) is ALWAYS attempted FIRST.
- Gemini is ONLY invoked as an automatic backup on connection error, timeout,
  HTTP 429, HTTP 5xx, model/provider unavailable, or invalid/empty response.
- Full conversation history, system instructions, and context are preserved.
- Gemini NEVER permanently replaces OpenRouter: once OpenRouter recovers,
  subsequent requests automatically route back to OpenRouter.
- Never exposes API keys or calls paid OpenRouter models.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any, Callable, Optional

from core.stability_engine import get_circuit_registry

PRIMARY_FREE_MODEL = "nvidia/nemotron-3.5-super-vl:free"
FREE_OPENROUTER_CHAIN: tuple[str, ...] = (
    PRIMARY_FREE_MODEL,
    "openrouter/free",
    "nvidia/nemotron-3.5-lightning:free",
    "particle-ai/particle-1:free",
)

_LOCK = threading.RLock()
_RECENT_FAILOVERS: deque[dict[str, Any]] = deque(maxlen=40)
_LAST_PROVIDER = "openrouter"
_LAST_MODEL = PRIMARY_FREE_MODEL
_LAST_FAILOVER_ACTIVE = False
_FAILOVER_COUNT = 0


@dataclass
class FailoverOutcome:
    ok: bool
    text: str
    provider: str               # "openrouter" | "gemini" | "none"
    model: str
    failover_used: bool
    failover_reason: str = ""
    latency_ms: float = 0.0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def format_messages_for_gemini(messages: list[dict[str, Any]]) -> str:
    """Preserve system instructions, conversation history, tool results, and user request."""
    lines: list[str] = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user").upper()
        content = str(m.get("content") or "").strip()
        if content:
            lines.append(f"{role}: {content}")
    return "\n\n".join(lines)


def _record_failover(reason: str, from_prov: str = "openrouter", to_prov: str = "gemini") -> None:
    global _FAILOVER_COUNT
    with _LOCK:
        _FAILOVER_COUNT += 1
        _RECENT_FAILOVERS.append({
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "from": from_prov,
            "to": to_prov,
            "reason": str(reason or "")[:180],
        })


def _set_last_provider(prov: str, model: str = "", failover_active: bool = False) -> None:
    global _LAST_PROVIDER, _LAST_MODEL, _LAST_FAILOVER_ACTIVE
    with _LOCK:
        _LAST_PROVIDER = prov
        if model:
            _LAST_MODEL = model
        _LAST_FAILOVER_ACTIVE = bool(failover_active)


def record_active_provider(prov: str, model: str = "", failover_active: bool = False) -> None:
    """Public thread-safe hook so llm_client/pipeline update live dashboard status."""
    _set_last_provider(prov, model, failover_active)


def get_failover_status() -> dict[str, Any]:
    reg = get_circuit_registry().snapshot()
    with _LOCK:
        return {
            "primary_provider": "openrouter",
            "primary_model": PRIMARY_FREE_MODEL,
            "backup_provider": "gemini",
            "last_provider": _LAST_PROVIDER,
            "last_model": _LAST_MODEL,
            "failover_active": _LAST_FAILOVER_ACTIVE,
            "failover_count": _FAILOVER_COUNT,
            "recent_failovers": list(_RECENT_FAILOVERS)[-10:],
            "openrouter_health": reg.get("openrouter", {"state": "CLOSED", "health_score": 1.0}),
            "gemini_health": reg.get("gemini", {"state": "CLOSED", "health_score": 1.0}),
        }


def reset_failover_stats() -> None:
    global _FAILOVER_COUNT, _LAST_PROVIDER, _LAST_MODEL, _LAST_FAILOVER_ACTIVE
    with _LOCK:
        _FAILOVER_COUNT = 0
        _LAST_PROVIDER = "openrouter"
        _LAST_MODEL = PRIMARY_FREE_MODEL
        _LAST_FAILOVER_ACTIVE = False
        _RECENT_FAILOVERS.clear()


def execute_with_failover(
    messages: list[dict[str, Any]],
    *,
    openrouter_fn: Callable[[list[dict[str, Any]], str], tuple[bool, str, str]],
    gemini_fn: Callable[[str], tuple[bool, str, str]],
    model_chain: Optional[list[str]] = None,
) -> FailoverOutcome:
    """
    Execute a chat request with OpenRouter ALWAYS PRIMARY and Gemini AUTOMATIC BACKUP.
    - `openrouter_fn(messages, model_id)` -> (ok, text, error_or_status)
    - `gemini_fn(prompt_text)` -> (ok, text, error_or_status)
    Automatically returns to OpenRouter on subsequent requests once healthy.
    """
    reg = get_circuit_registry()
    chain = list(model_chain or FREE_OPENROUTER_CHAIN)
    or_errors: list[str] = []

    # 1. Always attempt OpenRouter FIRST (unless its circuit breaker is OPEN)
    if reg.can_call("openrouter"):
        for mid in chain:
            t0 = time.perf_counter()
            try:
                ok, txt, info = openrouter_fn(messages, mid)
            except Exception as exc:
                ok, txt, info = False, "", f"{type(exc).__name__}: {exc}"
            dt = (time.perf_counter() - t0) * 1000.0
            if ok and str(txt or "").strip():
                reg.record_success("openrouter", dt)
                _set_last_provider("openrouter", mid, False)
                return FailoverOutcome(
                    ok=True,
                    text=str(txt).strip(),
                    provider="openrouter",
                    model=mid,
                    failover_used=False,
                    latency_ms=round(dt, 1),
                )
            or_errors.append(f"{mid}: {info or 'empty'}")
        # All OpenRouter free candidates failed this turn
        reason = " | ".join(or_errors) or "OpenRouter unavailable"
        reg.record_failure("openrouter", reason)
    else:
        reason = "OpenRouter circuit OPEN — temporarily failing over to Gemini"

    # 2. Automatic Gemini SECONDARY BACKUP (preserves full conversation history & system instructions)
    _record_failover(reason, "openrouter", "gemini")
    prompt = format_messages_for_gemini(messages)
    t0 = time.perf_counter()
    try:
        g_ok, g_txt, g_info = gemini_fn(prompt)
    except Exception as exc:
        g_ok, g_txt, g_info = False, "", f"{type(exc).__name__}: {exc}"
    dt = (time.perf_counter() - t0) * 1000.0

    if g_ok and str(g_txt or "").strip():
        reg.record_success("gemini", dt)
        _set_last_provider("gemini", "gemini-fast", True)
        return FailoverOutcome(
            ok=True,
            text=str(g_txt).strip(),
            provider="gemini",
            model="gemini-fast",
            failover_used=True,
            failover_reason=reason,
            latency_ms=round(dt, 1),
        )

    reg.record_failure("gemini", g_info or "empty")
    return FailoverOutcome(
        ok=False,
        text="",
        provider="none",
        model="",
        failover_used=True,
        failover_reason=reason,
        latency_ms=round(dt, 1),
        error=f"OpenRouter failed ({reason}) | Gemini failed ({g_info or 'empty'})",
    )
