"""
core/model_router.py — Free-Only Complexity-Aware Multi-Model Router.

Enforces:
- Strict zero-price guard before every API call (never calls paid models or openrouter/auto)
- Hard maximum of 4 models per complex/critical task
- Daily request budget guard (configurable)
- Sequential & bounded parallel specialist execution
- Automatic fallback to healthy free models on 429/404/timeout
- Evidence-first consensus via `core.model_consensus.reach_consensus`
"""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Generator, Optional

import requests

_HTTP_SESSION_LOCK = threading.Lock()
_HTTP_SESSION: requests.Session | None = None
_SENTENCE_BOUNDARY_RE = re.compile(r"(?<=[.!?।])\s+|(?<=\n)\s*\n+")


def _get_http_session() -> requests.Session:
    """Shared keep-alive HTTP session to eliminate repeated TCP/TLS handshakes."""
    global _HTTP_SESSION
    with _HTTP_SESSION_LOCK:
        if _HTTP_SESSION is None:
            _HTTP_SESSION = requests.Session()
        return _HTTP_SESSION


class SentenceBuffer:
    """Buffers streamed text chunks into complete speakable sentences (EN / Tamil / Tanglish)."""

    def __init__(self) -> None:
        self._buf = ""

    def push(self, chunk: str) -> list[str]:
        if not chunk:
            return []
        self._buf += chunk
        parts = _SENTENCE_BOUNDARY_RE.split(self._buf)
        if len(parts) <= 1:
            return []
        complete = [p.strip() for p in parts[:-1] if p.strip()]
        self._buf = parts[-1]
        return complete

    def flush(self) -> list[str]:
        rem = self._buf.strip()
        self._buf = ""
        return [rem] if rem else []

from core.model_consensus import reach_consensus
from core.model_registry import (
    OPENROUTER_BASE,
    FreeModelRegistry,
    _load_openrouter_key,
    get_free_model_registry,
)

MAX_MODELS_PER_TASK = 4
DEFAULT_DAILY_BUDGET = 120

_ROLE_PLAN: dict[str, list[str]] = {
    "simple": ["coding"],
    "medium": ["coding", "critic"],
    "complex": ["planner", "coding", "debugging", "critic"],
    "critical": ["coding", "critic", "testing", "synthesizer"],
}


def extract_final_content(message: Any) -> tuple[bool, str, str]:
    """
    Strictly extract ONLY user-facing final `message.content`.
    NEVER falls back to `message.reasoning`, NEVER exposes internal chain-of-thought.
    Returns (valid, clean_text, reason_if_invalid).
    """
    if not isinstance(message, dict):
        return False, "", "malformed_message"
    raw = message.get("content")
    if isinstance(raw, list):
        # Handle OpenAI-style multipart text blocks only
        parts = [str(p.get("text", "")) for p in raw if isinstance(p, dict) and p.get("type") == "text"]
        text = "".join(parts).strip()
    elif isinstance(raw, str):
        text = raw.strip()
    else:
        return False, "", "empty_content"

    if not text:
        if message.get("reasoning"):
            return False, "", "reasoning_only_no_content"
        return False, "", "empty_content"
    return True, text, ""


class FreeModelRouter:
    """Orchestrates strictly free OpenRouter specialist models with budget & fallback guards."""

    def __init__(
        self,
        registry: Optional[FreeModelRegistry] = None,
        *,
        daily_budget: int = DEFAULT_DAILY_BUDGET,
        max_models_per_task: int = MAX_MODELS_PER_TASK,
    ) -> None:
        self.registry = registry or get_free_model_registry()
        self.daily_budget = max(1, int(daily_budget))
        self.max_models_per_task = max(1, min(MAX_MODELS_PER_TASK, int(max_models_per_task)))
        self._lock = threading.Lock()
        self._daily_count = 0
        self._day_key = time.strftime("%Y-%m-%d")

    def _consume_budget(self) -> bool:
        today = time.strftime("%Y-%m-%d")
        with self._lock:
            if today != self._day_key:
                self._day_key = today
                self._daily_count = 0
            if self._daily_count >= self.daily_budget:
                return False
            self._daily_count += 1
            return True

    def select_specialists(self, complexity: str = "simple", roles: Optional[list[str]] = None) -> list[tuple[str, str]]:
        """Return unique (role, model_id) pairs capped at `max_models_per_task`."""
        wanted = roles or _ROLE_PLAN.get((complexity or "simple").lower(), ["coding"])
        wanted = wanted[: self.max_models_per_task]
        chosen: list[tuple[str, str]] = []
        used_ids: set[str] = set()

        for role in wanted:
            cands = self.registry.models_for_role(role)
            pick = next((m.model_id for m in cands if m.model_id not in used_ids), None)
            if pick is None and cands:
                pick = cands[0].model_id
            if pick is not None:
                chosen.append((role, pick))
                used_ids.add(pick)
        return chosen

    def call_single(
        self,
        model_id: str,
        messages: list[dict[str, Any]],
        *,
        max_tokens: int = 384,
        timeout: float = 25.0,
        caller: Optional[Callable[..., dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Call ONE strictly-free verified model. Blocks paid/unverified models and NEVER returns reasoning."""
        if not self.registry.is_allowed(model_id):
            return {
                "ok": False,
                "model": model_id,
                "error": f"BLOCKED by Free-Only Policy: '{model_id}' is not verified free.",
            }
        if not self._consume_budget():
            return {"ok": False, "model": model_id, "error": "Daily free-model request budget reached."}

        t0 = time.perf_counter()
        if caller is not None:
            res = caller(model_id=model_id, messages=messages, max_tokens=max_tokens, timeout=timeout)
            dt = (time.perf_counter() - t0) * 1000.0
            # Even custom callers must not return reasoning-only text
            ok = bool(res.get("ok")) and bool(str(res.get("text") or "").strip())
            err = str(res.get("error") or ("" if ok else "empty_content"))
            self.registry.record_result(model_id, ok, dt, int(res.get("tokens", 0)), err)
            return {**res, "ok": ok, "error": err, "model": model_id, "latency_ms": round(dt, 1)}

        key = _load_openrouter_key()
        if not key:
            return {"ok": False, "model": model_id, "error": "OPENROUTER_API_KEY not configured."}

        # Up to 2 attempts: initial budget, then 1 bounded retry with larger max_tokens if empty/reasoning-only
        budgets = [max(128, int(max_tokens))]
        bigger = max(640, budgets[0] * 2)
        if bigger > budgets[0]:
            budgets.append(bigger)

        last_err = "empty_content"
        last_status = 0
        for budget in budgets:
            try:
                r = _get_http_session().post(
                    f"{OPENROUTER_BASE}/chat/completions",
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={"model": model_id, "messages": messages, "max_tokens": budget, "temperature": 0},
                    timeout=timeout,
                )
                last_status = r.status_code
                dt = (time.perf_counter() - t0) * 1000.0
                if r.status_code != 200:
                    last_err = f"HTTP {r.status_code}"
                    self.registry.record_result(model_id, False, dt, 0, last_err)
                    return {"ok": False, "model": model_id, "status": r.status_code, "error": last_err, "latency_ms": round(dt, 1)}
                data = r.json()
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                valid, text, reason = extract_final_content(msg)
                toks = int((data.get("usage") or {}).get("total_tokens", 0))
                if valid:
                    self.registry.record_result(model_id, True, dt, toks, "")
                    return {
                        "ok": True,
                        "model": model_id,
                        "returned_model": data.get("model", model_id),
                        "text": text,
                        "tokens": toks,
                        "max_tokens_used": budget,
                        "latency_ms": round(dt, 1),
                    }
                last_err = reason or "empty_content"
                if reason == "reasoning_only_no_content" or choice.get("finish_reason") == "length":
                    continue  # retry once with larger token budget
                break
            except Exception as exc:
                dt = (time.perf_counter() - t0) * 1000.0
                last_err = f"{type(exc).__name__}"
                self.registry.record_result(model_id, False, dt, 0, last_err)
                return {"ok": False, "model": model_id, "error": last_err, "latency_ms": round(dt, 1)}

        dt = (time.perf_counter() - t0) * 1000.0
        self.registry.record_result(model_id, False, dt, 0, last_err)
        return {"ok": False, "model": model_id, "status": last_status, "error": last_err, "latency_ms": round(dt, 1)}

    def stream_single(
        self,
        model_id: str,
        messages: list[dict[str, Any]],
        *,
        max_tokens: int = 384,
        timeout: float = 30.0,
        cancel_event: Optional[threading.Event] = None,
    ) -> Generator[dict[str, Any], None, None]:
        """
        True SSE streaming from OpenRouter. Yields events:
          {"type": "chunk", "text": str, "ttft_ms": float}
          {"type": "done", "text": str, "ttft_ms": float, "latency_ms": float}
          {"type": "error", "error": str}
        STRICTLY ignores `delta.reasoning` — ONLY yields user-facing `delta.content`.
        Honors `cancel_event` immediately for clean barge-in/interruption.
        """
        if not self.registry.is_allowed(model_id):
            yield {"type": "error", "error": f"BLOCKED by Free-Only Policy: '{model_id}' is not verified free."}
            return
        if not self._consume_budget():
            yield {"type": "error", "error": "Daily free-model request budget reached."}
            return
        key = _load_openrouter_key()
        if not key:
            yield {"type": "error", "error": "OPENROUTER_API_KEY not configured."}
            return

        t0 = time.perf_counter()
        ttft_ms = 0.0
        parts: list[str] = []
        try:
            with _get_http_session().post(
                f"{OPENROUTER_BASE}/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": model_id, "messages": messages, "max_tokens": max_tokens, "stream": True, "temperature": 0.3},
                timeout=timeout,
                stream=True,
            ) as r:
                if r.status_code != 200:
                    err = f"HTTP {r.status_code}"
                    self.registry.record_result(model_id, False, (time.perf_counter() - t0) * 1000.0, 0, err)
                    yield {"type": "error", "error": err}
                    return
                for raw_line in r.iter_lines(decode_unicode=True):
                    if cancel_event is not None and cancel_event.is_set():
                        yield {"type": "done", "text": "".join(parts).strip(), "ttft_ms": round(ttft_ms, 1), "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1), "interrupted": True}
                        return
                    if not raw_line or not raw_line.startswith("data:"):
                        continue
                    payload = raw_line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        obj = json.loads(payload)
                    except Exception:
                        continue
                    delta = ((obj.get("choices") or [{}])[0].get("delta") or {})
                    # NEVER yield delta.reasoning — strictly user-facing delta.content
                    piece = delta.get("content")
                    if isinstance(piece, str) and piece:
                        if ttft_ms == 0.0:
                            ttft_ms = (time.perf_counter() - t0) * 1000.0
                        parts.append(piece)
                        yield {"type": "chunk", "text": piece, "ttft_ms": round(ttft_ms, 1)}
            full = "".join(parts).strip()
            total_ms = (time.perf_counter() - t0) * 1000.0
            if not full:
                self.registry.record_result(model_id, False, total_ms, 0, "empty_stream_content")
                yield {"type": "error", "error": "empty_stream_content"}
                return
            self.registry.record_result(model_id, True, total_ms, 0, "")
            yield {"type": "done", "text": full, "ttft_ms": round(ttft_ms, 1), "latency_ms": round(total_ms, 1)}
        except Exception as exc:
            dt = (time.perf_counter() - t0) * 1000.0
            self.registry.record_result(model_id, False, dt, 0, type(exc).__name__)
            yield {"type": "error", "error": f"{type(exc).__name__}"}

    def run_multi_agent(
        self,
        request: str,
        *,
        complexity: str = "simple",
        roles: Optional[list[str]] = None,
        parallel: bool = True,
        max_tokens: int = 160,
        caller: Optional[Callable[..., dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Run complexity-bounded free specialist models and synthesize via evidence-first consensus."""
        plan = self.select_specialists(complexity=complexity, roles=roles)
        if not plan:
            return {"ok": False, "error": "No eligible free models available in registry.", "outputs": []}

        messages = [{"role": "user", "content": request}]
        outputs: list[dict[str, Any]] = []

        def _invoke(role: str, mid: str) -> dict[str, Any]:
            r = self.call_single(mid, messages, max_tokens=max_tokens, caller=caller)
            return {**r, "role": role}

        if parallel and len(plan) > 1:
            with ThreadPoolExecutor(max_workers=min(self.max_models_per_task, len(plan))) as pool:
                futs = [pool.submit(_invoke, role, mid) for role, mid in plan]
                for fut in as_completed(futs):
                    outputs.append(fut.result())
        else:
            for role, mid in plan:
                outputs.append(_invoke(role, mid))

        cons = reach_consensus(request, outputs)
        return {
            "ok": bool(cons.answer),
            "complexity": complexity,
            "plan": plan,
            "outputs": outputs,
            "consensus": cons.to_dict(),
        }
