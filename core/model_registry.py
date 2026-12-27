"""
core/model_registry.py — Strictly Free-Only OpenRouter Specialist Model Registry.

SECURITY & COST POLICY:
- Discovers models from `GET https://openrouter.ai/api/v1/models/user`.
- ONLY registers/allows models with explicitly verified `prompt == 0.0` AND `completion == 0.0`.
- Strictly blocks paid models, unverified pricing, and `openrouter/auto`.
- Never prints, logs, or exposes the OpenRouter API key.
- Detects non-chat / audio-only models (e.g., lyria) so they are never assigned to chat/code roles.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

import requests

OPENROUTER_BASE = "https://openrouter.ai/api/v1"
FORBIDDEN_MODEL_IDS: frozenset[str] = frozenset({"openrouter/auto"})
NON_CHAT_TOKENS: tuple[str, ...] = ("lyria", "whisper", "tts", "embed", "rerank")

SPECIALIST_ROLES: tuple[str, ...] = (
    "planner",
    "coding",
    "debugging",
    "architecture",
    "vision",
    "research",
    "testing",
    "critic",
    "synthesizer",
    "router",
)


@dataclass
class FreeModelInfo:
    model_id: str
    name: str
    provider: str
    context_length: int
    prompt_price: float
    completion_price: float
    is_chat: bool
    supports_tools: bool
    supports_reasoning: bool
    supports_vision: bool
    supports_structured: bool
    input_modalities: list[str] = field(default_factory=list)
    output_modalities: list[str] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)
    available: bool = True
    avg_latency_ms: float = 0.0
    request_count: int = 0
    failure_count: int = 0
    total_tokens: int = 0
    last_error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_strictly_free_pricing(pricing: Optional[dict[str, Any]]) -> bool:
    """Return True ONLY when both prompt and completion prices explicitly parse to 0.0."""
    if not isinstance(pricing, dict):
        return False
    if "prompt" not in pricing or "completion" not in pricing:
        return False
    try:
        p_in = float(pricing["prompt"])
        p_out = float(pricing["completion"])
        return p_in == 0.0 and p_out == 0.0
    except (TypeError, ValueError):
        return False


def _assign_roles(m: FreeModelInfo) -> list[str]:
    if not m.is_chat:
        return []
    roles: list[str] = []
    if m.supports_vision:
        roles.append("vision")
    if m.supports_tools:
        roles.extend(["router", "research", "testing"])
    if m.supports_reasoning:
        roles.extend(["planner", "architecture", "critic", "debugging"])
    if m.supports_tools or m.supports_reasoning or m.context_length >= 128_000:
        roles.append("coding")
    roles.append("synthesizer")
    return sorted(set(roles))


def _load_openrouter_key() -> str:
    try:
        from core.ai_dev_hub import _get_provider_key, _read_dotenv_key
        return (
            _get_provider_key("openrouter")
            or os.environ.get("OPENROUTER_API_KEY")
            or _read_dotenv_key("OPENROUTER_API_KEY")
            or ""
        ).strip()
    except Exception:
        return (os.environ.get("OPENROUTER_API_KEY") or "").strip()


class FreeModelRegistry:
    """Thread-safe registry of strictly free OpenRouter models with live discovery."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._models: dict[str, FreeModelInfo] = {}
        self._last_refresh_ts: float = 0.0

    def refresh_from_api(self, timeout: float = 20.0) -> dict[str, Any]:
        key = _load_openrouter_key()
        if not key:
            return {"ok": False, "error": "OPENROUTER_API_KEY not configured.", "count": 0}
        try:
            r = requests.get(
                f"{OPENROUTER_BASE}/models/user",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                timeout=timeout,
            )
            if r.status_code != 200:
                return {"ok": False, "error": f"OpenRouter HTTP {r.status_code}", "count": 0}
            raw_list = r.json().get("data") or []
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "count": 0}

        return self.load_from_raw(raw_list)

    def load_from_raw(self, raw_models: list[dict[str, Any]]) -> dict[str, Any]:
        discovered: dict[str, FreeModelInfo] = {}
        blocked_paid = 0
        for raw in raw_models:
            mid = str(raw.get("id") or "").strip()
            if not mid or mid in FORBIDDEN_MODEL_IDS:
                blocked_paid += 1
                continue
            if not is_strictly_free_pricing(raw.get("pricing")):
                blocked_paid += 1
                continue
            params = set(raw.get("supported_parameters") or [])
            arch = raw.get("architecture") or {}
            in_mod = list(arch.get("input_modalities") or ["text"])
            out_mod = list(arch.get("output_modalities") or ["text"])
            is_chat = ("text" in out_mod) and not any(tok in mid.lower() for tok in NON_CHAT_TOKENS)
            info = FreeModelInfo(
                model_id=mid,
                name=str(raw.get("name") or mid),
                provider=mid.split("/", 1)[0] if "/" in mid else "openrouter",
                context_length=int(raw.get("context_length") or 0),
                prompt_price=0.0,
                completion_price=0.0,
                is_chat=is_chat,
                supports_tools=("tools" in params or "tool_choice" in params),
                supports_reasoning=("reasoning" in params or "include_reasoning" in params),
                supports_vision=("image" in in_mod),
                supports_structured=("structured_outputs" in params or "response_format" in params),
                input_modalities=in_mod,
                output_modalities=out_mod,
            )
            info.roles = _assign_roles(info)
            discovered[mid] = info

        with self._lock:
            self._models = discovered
            self._last_refresh_ts = time.time()

        return {
            "ok": True,
            "free_count": len(discovered),
            "chat_free_count": sum(1 for m in discovered.values() if m.is_chat),
            "blocked_paid_or_forbidden": blocked_paid,
        }

    def is_allowed(self, model_id: str) -> bool:
        mid = (model_id or "").strip()
        if not mid or mid in FORBIDDEN_MODEL_IDS:
            return False
        with self._lock:
            info = self._models.get(mid)
            return bool(info is not None and info.prompt_price == 0.0 and info.completion_price == 0.0)

    def list_models(self, *, chat_only: bool = False) -> list[FreeModelInfo]:
        with self._lock:
            vals = list(self._models.values())
        if chat_only:
            vals = [m for m in vals if m.is_chat]
        return sorted(vals, key=lambda m: (not m.available, m.avg_latency_ms or 9999.0, -m.context_length))

    def models_for_role(self, role: str) -> list[FreeModelInfo]:
        r = (role or "").strip().lower()
        with self._lock:
            cands = [m for m in self._models.values() if m.is_chat and r in m.roles]
        # Prefer verified healthy low-latency models with rich capabilities
        def _rank(m: FreeModelInfo) -> tuple:
            score = (
                int(m.available) * 10
                + int(m.supports_tools) * 3
                + int(m.supports_reasoning) * 2
                + int(m.supports_vision and r == "vision") * 5
            )
            if m.model_id == "nvidia/nemotron-3.5-super-vl:free":
                score += 4
            elif m.model_id == "openrouter/free":
                score += 3
            return (-score, m.failure_count, m.avg_latency_ms or 4000.0, -m.context_length)
        return sorted(cands, key=_rank)

    def record_result(self, model_id: str, ok: bool, latency_ms: float = 0.0, tokens: int = 0, error: str = "") -> None:
        with self._lock:
            m = self._models.get(model_id)
            if m is None:
                return
            m.request_count += 1
            m.total_tokens += max(0, int(tokens))
            if ok:
                m.available = True
                m.last_error = ""
                if m.avg_latency_ms == 0.0:
                    m.avg_latency_ms = latency_ms
                else:
                    m.avg_latency_ms = round(m.avg_latency_ms * 0.7 + latency_ms * 0.3, 1)
            else:
                m.failure_count += 1
                m.last_error = str(error or "")[:160]
                if "429" in m.last_error or "404" in m.last_error:
                    m.available = False

    def summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "total_free": len(self._models),
                "chat_ready": sum(1 for m in self._models.values() if m.is_chat),
                "total_requests": sum(m.request_count for m in self._models.values()),
                "total_tokens": sum(m.total_tokens for m in self._models.values()),
                "last_refresh_ts": self._last_refresh_ts,
                "free_only_enforced": True,
            }


_DEFAULT_REGISTRY = FreeModelRegistry()


def get_free_model_registry() -> FreeModelRegistry:
    return _DEFAULT_REGISTRY
