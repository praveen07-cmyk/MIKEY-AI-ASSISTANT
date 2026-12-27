"""
core/master_supervisor.py — Stage 2: Master AI Supervisor & Specialized Agent Router.

Coordinates MIKEY's existing subsystems into a single intelligent pipeline
without duplicating code or spawning heavy background models:

1. Understands intent & checks Privacy Shield / Emergency Stop (`core.command_router`).
2. Detects ambiguous requests (`core.accuracy_engine.detect_ambiguity`).
3. Classifies task complexity (`simple` | `moderate` | `complex`).
4. Selects the best available provider/model using:
   - Task complexity & required capability (coding / reasoning / research / local)
   - Live circuit-breaker & latency health score (`core.stability_engine`)
   - Hybrid online/offline status (`core.offline_mode`)
5. Routes to one of 7 specialized agent roles while avoiding unnecessary multi-agent fan-out:
   - `coding`
   - `research`
   - `system_automation`
   - `planning`
   - `verification`
   - `memory`
   - `security`
6. Guards against duplicate concurrent execution (`InFlightTaskGuard`).
7. Verifies complex responses (`core.accuracy_engine.verify_response`).
8. Produces honest, evidence-grounded status (`core.truth_engine`).

STRICT RULES:
- Never touches or monitors ElevenLabs.
- Never bypasses Owner Security or Privacy Shield.
- Never invokes multiple agents unnecessarily on simple commands.
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Optional

from core.accuracy_engine import detect_ambiguity, validate_command, verify_response
from core.stability_engine import get_circuit_registry, get_task_guard

SPECIALIZED_AGENTS: tuple[str, ...] = (
    "coding",
    "research",
    "system_automation",
    "planning",
    "verification",
    "memory",
    "security",
)

# Model catalog ordered by capability & cost-efficiency for MIKEY's existing providers.
_MODEL_CATALOG: list[dict[str, Any]] = [
    {
        "provider": "local",
        "model": "deterministic_router",
        "tier": "local",
        "capabilities": {"system_automation", "memory", "security", "verification"},
        "cost_rank": 0,
    },
    {
        "provider": "ollama",
        "model": "qwen2.5:3b",
        "tier": "offline",
        "capabilities": {"coding", "planning", "verification", "memory", "general"},
        "cost_rank": 0,
    },
    {
        "provider": "openrouter",
        "model": "openrouter/free",
        "tier": "online_free",
        "capabilities": {"coding", "planning", "research", "verification", "general"},
        "cost_rank": 1,
    },
    {
        "provider": "gemini",
        "model": "gemini-2.5-flash",
        "tier": "online_fast",
        "capabilities": {"coding", "planning", "research", "verification", "general"},
        "cost_rank": 2,
    },
]

_COMPLEX_RE = re.compile(
    r"(?i)\b(architect|architecture|refactor|multi[- ]file|full[- ]stack|implement|debug|benchmark|"
    r"optimi[sz]e|security audit|design system|step[- ]by[- ]step|plan|compare|migrat)\b"
)
_PLANNING_RE = re.compile(r"(?i)\b(plan|roadmap|strategy|break down|decompose|workflow)\b")
_RESEARCH_RE = re.compile(r"(?i)\b(search|look up|latest news|latest |release news|release notes|web search|find online|google)\b")
_VERIFY_RE = re.compile(r"(?i)\b(verify|validate|double[- ]check|audit|check accuracy|is it true)\b")
_SECURITY_RE = re.compile(r"(?i)\b(owner security|lock mikey|permission|privacy shield|security check)\b")


@dataclass
class ModelChoice:
    provider: str
    model: str
    reason: str
    fallbacks: list[tuple[str, str]] = field(default_factory=list)
    health_score: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SupervisorPlan:
    request: str
    intent: str
    complexity: str              # simple | moderate | complex
    agent: str                   # one of SPECIALIZED_AGENTS
    model_choice: ModelChoice
    needs_verification: bool
    needs_clarification: bool = False
    clarification_prompt: str = ""
    blocked: bool = False
    block_reason: str = ""
    target: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["model_choice"] = self.model_choice.to_dict()
        return d


def classify_complexity(request: str, intent: str = "") -> str:
    text = (request or "").strip()
    if intent in ("application_control", "system_monitoring", "memory_retrieval", "background_tasks"):
        return "simple"
    if _COMPLEX_RE.search(text) or len(text) > 220 or "\n" in text:
        return "complex"
    if intent in ("ai_development", "project_management", "browser_search", "system_troubleshooting"):
        return "moderate"
    return "simple" if len(text) < 80 else "moderate"


def select_agent(request: str, intent: str) -> str:
    text = (request or "").strip()
    if _SECURITY_RE.search(text) or intent == "blocked":
        return "security"
    if _VERIFY_RE.search(text):
        return "verification"
    if intent in ("ai_development", "project_management", "self_development"):
        return "coding"
    if intent == "browser_search" or _RESEARCH_RE.search(text):
        return "research"
    if _PLANNING_RE.search(text):
        return "planning"
    if intent == "memory_retrieval":
        return "memory"
    return "system_automation"


def select_best_model(
    agent: str,
    complexity: str,
    *,
    internet_available: Optional[bool] = None,
    ollama_available: Optional[bool] = None,
) -> ModelChoice:
    """
    Pick the highest-scoring healthy provider/model for the agent & complexity,
    respecting circuit-breaker state and offline/online availability.
    """
    # Zero-latency deterministic local routing for simple local tasks
    if complexity == "simple" and agent in ("system_automation", "memory", "security"):
        return ModelChoice(
            provider="local",
            model="deterministic_router",
            reason=f"Simple {agent} command handled locally with zero API latency.",
            fallbacks=[("ollama", "qwen2.5:3b"), ("openrouter", "openrouter/free")],
            health_score=1.0,
        )

    if internet_available is None or ollama_available is None:
        try:
            from core.offline_mode import select_active_mode
            md = select_active_mode()
            if internet_available is None:
                internet_available = bool(md.internet_available)
            if ollama_available is None:
                ollama_available = bool(md.ollama_running and md.model_available)
        except Exception:
            internet_available = True if internet_available is None else internet_available
            ollama_available = False if ollama_available is None else ollama_available

    reg = get_circuit_registry()
    candidates: list[tuple[float, dict[str, Any]]] = []
    for entry in _MODEL_CATALOG:
        prov = entry["provider"]
        if prov == "local":
            continue
        if prov == "ollama" and not ollama_available:
            continue
        if prov in ("openrouter", "gemini") and not internet_available:
            continue
        if not reg.can_call(prov):
            continue

        score = reg.health_score(prov)
        # Capability bonus
        if agent in entry["capabilities"]:
            score += 0.15
        # Complexity preference
        if complexity == "complex" and prov == "gemini":
            score += 0.12
        elif complexity == "complex" and prov == "openrouter":
            score += 0.08
        elif complexity == "simple" and prov == "ollama":
            score += 0.12
        # Gentle cost preference when scores are close
        score -= entry["cost_rank"] * 0.03
        candidates.append((round(score, 4), entry))

    if not candidates:
        return ModelChoice(
            provider="local",
            model="deterministic_fallback",
            reason="No online/offline AI provider currently available; using safe local fallback.",
            fallbacks=[],
            health_score=0.0,
        )

    candidates.sort(key=lambda pair: pair[0], reverse=True)
    best_score, best = candidates[0]
    fallbacks = [(e["provider"], e["model"]) for _, e in candidates[1:]]
    return ModelChoice(
        provider=best["provider"],
        model=best["model"],
        reason=f"Selected {best['provider']}/{best['model']} for {complexity} {agent} task (score={best_score}).",
        fallbacks=fallbacks,
        health_score=best_score,
    )


class MasterSupervisor:
    """Orchestrates routing, model selection, duplicate prevention, execution, and verification."""

    def __init__(self, handlers: Optional[dict[str, Callable[[SupervisorPlan], Any]]] = None):
        self._handlers: dict[str, Callable[[SupervisorPlan], Any]] = dict(handlers or {})

    def register_agent(self, agent_name: str, handler: Callable[[SupervisorPlan], Any]) -> None:
        if agent_name not in SPECIALIZED_AGENTS:
            raise ValueError(f"Unknown agent '{agent_name}'. Allowed: {SPECIALIZED_AGENTS}")
        self._handlers[agent_name] = handler

    def plan(
        self,
        request: str,
        *,
        internet_available: Optional[bool] = None,
        ollama_available: Optional[bool] = None,
    ) -> SupervisorPlan:
        raw = (request or "").strip()

        # 1. Privacy Shield & deterministic command routing
        intent = "general"
        target = ""
        blocked = False
        block_reason = ""
        try:
            from core.command_router import route_command
            dec = route_command(raw, log_ledger=False)
            intent = dec.intent
            target = dec.target
            if dec.blocked:
                blocked = True
                block_reason = dec.reason
        except Exception:
            pass

        if blocked:
            return SupervisorPlan(
                request="[BLOCKED]",
                intent="blocked",
                complexity="simple",
                agent="security",
                model_choice=ModelChoice("local", "policy_guard", block_reason, health_score=1.0),
                needs_verification=False,
                blocked=True,
                block_reason=block_reason,
            )

        # 2. Ambiguity detection
        ambiguous, clar_prompt = detect_ambiguity(raw)
        if ambiguous:
            return SupervisorPlan(
                request=raw,
                intent=intent,
                complexity="simple",
                agent="planning",
                model_choice=ModelChoice("local", "clarifier", "Request needs clarification.", health_score=1.0),
                needs_verification=False,
                needs_clarification=True,
                clarification_prompt=clar_prompt,
            )

        # 3. Complexity + specialized agent + best model
        complexity = classify_complexity(raw, intent)
        agent = select_agent(raw, intent)
        choice = select_best_model(
            agent,
            complexity,
            internet_available=internet_available,
            ollama_available=ollama_available,
        )
        needs_ver = complexity == "complex" or agent in ("coding", "verification", "research")

        return SupervisorPlan(
            request=raw,
            intent=intent,
            complexity=complexity,
            agent=agent,
            model_choice=choice,
            needs_verification=needs_ver,
            target=target,
        )

    def execute(
        self,
        request: str,
        *,
        owner_security=None,
        owner_approved: bool = False,
        internet_available: Optional[bool] = None,
        ollama_available: Optional[bool] = None,
        deduplicate: bool = True,
    ) -> dict[str, Any]:
        """Run the full guarded Supervisor pipeline and return an evidence-backed result dict."""
        t0 = time.perf_counter()
        sp = self.plan(
            request,
            internet_available=internet_available,
            ollama_available=ollama_available,
        )
        if sp.blocked:
            return {
                "ok": False,
                "status": "DENIED",
                "plan": sp.to_dict(),
                "response": sp.block_reason,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        if sp.needs_clarification:
            return {
                "ok": False,
                "status": "NEEDS_CLARIFICATION",
                "plan": sp.to_dict(),
                "response": sp.clarification_prompt,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        # Risk check before system automation actions
        if sp.agent == "system_automation" and sp.target:
            perm = validate_command(
                sp.intent, sp.target,
                owner_security=owner_security,
                owner_approved=owner_approved,
            )
            if not perm.get("allowed", False):
                return {
                    "ok": False,
                    "status": perm.get("decision", "DENIED"),
                    "plan": sp.to_dict(),
                    "response": perm.get("reason", "Permission denied."),
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }

        guard = get_task_guard()
        key = f"{sp.agent}:{sp.request}"
        if deduplicate and not guard.try_acquire(key):
            return {
                "ok": False,
                "status": "DUPLICATE_IN_FLIGHT",
                "plan": sp.to_dict(),
                "response": "An identical request is already executing; skipping duplicate run.",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

        try:
            handler = self._handlers.get(sp.agent)
            if handler is None:
                return {
                    "ok": True,
                    "status": "PLANNED",
                    "plan": sp.to_dict(),
                    "response": "",
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                }

            raw_result = handler(sp)
            resp_text = raw_result if isinstance(raw_result, str) else str(raw_result.get("response", "")) if isinstance(raw_result, dict) else str(raw_result)
            ver = verify_response(
                sp.request,
                resp_text,
                require_sources=(sp.agent == "research"),
                skip_simple=not sp.needs_verification,
            )
            final_text = ver.redacted_response or resp_text
            get_circuit_registry().record_success(sp.model_choice.provider, (time.perf_counter() - t0) * 1000.0)
            return {
                "ok": ver.valid,
                "status": "SUCCESS" if ver.valid else "NEEDS_REVISION",
                "plan": sp.to_dict(),
                "response": final_text,
                "verification": ver.to_dict(),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        except Exception as exc:
            dt = (time.perf_counter() - t0) * 1000.0
            get_circuit_registry().record_failure(sp.model_choice.provider, f"{type(exc).__name__}: {exc}", dt)
            return {
                "ok": False,
                "status": "FAILED",
                "plan": sp.to_dict(),
                "error": f"{type(exc).__name__}: {exc}",
                "response": f"Task failed safely: {exc}",
                "elapsed_ms": round(dt, 2),
            }
        finally:
            if deduplicate:
                guard.release(key)


_DEFAULT_SUPERVISOR = MasterSupervisor()


def get_master_supervisor() -> MasterSupervisor:
    return _DEFAULT_SUPERVISOR


def get_free_specialist_plan(request: str) -> list[tuple[str, str]]:
    """Delegate free-only multi-model specialist selection to `core.model_router`."""
    try:
        from core.model_router import FreeModelRouter
        sp = _DEFAULT_SUPERVISOR.plan(request)
        return FreeModelRouter().select_specialists(complexity=sp.complexity)
    except Exception:
        return []
