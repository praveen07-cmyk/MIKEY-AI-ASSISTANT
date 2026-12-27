"""
core/stability_engine.py — Stability, Recovery, Health Scoring & Concurrency Guard.

Pure-stdlib, thread-safe, zero-bloat reliability layer for MIKEY AI Assistant:
- Per-provider rolling health score (success rate, avg & P95 latency, errors)
- Circuit breaker (CLOSED -> OPEN -> HALF_OPEN) to stop cascading failures
- Bounded exponential backoff with jitter for transient errors
- Duplicate in-flight task deduplication (prevents double-execution races)
- Bounded cancellable worker pool (prevents uncontrolled thread spawning on 8GB RAM)

STRICT EXCLUSION:
- ElevenLabs (`elevenlabs`) is strictly excluded from monitoring/health tracking.
"""

from __future__ import annotations

import hashlib
import math
import random
import threading
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Optional, TypeVar

T = TypeVar("T")

EXCLUDED_PROVIDERS: frozenset[str] = frozenset({"elevenlabs", "eleven_labs", "jessica"})
_MAX_LATENCY_SAMPLES = 40
_DEFAULT_MAX_WORKERS = 4  # Conservative for 8 GB RAM Windows laptop


def _is_excluded(provider: str) -> bool:
    p = (provider or "").strip().lower()
    return any(ex in p for ex in EXCLUDED_PROVIDERS)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, math.ceil((pct / 100.0) * len(s)) - 1))
    return round(s[idx], 2)


@dataclass
class ProviderHealthState:
    provider: str
    state: str = "CLOSED"            # CLOSED | OPEN | HALF_OPEN
    total_calls: int = 0
    success_calls: int = 0
    failure_calls: int = 0
    consecutive_failures: int = 0
    opened_at: float = 0.0
    last_error: str = ""
    last_success_ts: float = 0.0
    latencies_ms: deque = field(default_factory=lambda: deque(maxlen=_MAX_LATENCY_SAMPLES))

    @property
    def success_rate(self) -> float:
        if self.total_calls == 0:
            return 1.0  # Optimistic prior until real telemetry arrives
        return round(self.success_calls / self.total_calls, 4)

    @property
    def avg_latency_ms(self) -> float:
        if not self.latencies_ms:
            return 0.0
        return round(sum(self.latencies_ms) / len(self.latencies_ms), 2)

    @property
    def p95_latency_ms(self) -> float:
        return _percentile(list(self.latencies_ms), 95.0)

    def health_score(self) -> float:
        """0.0 (down/open) to 1.0 (fast & reliable)."""
        if self.state == "OPEN":
            return 0.0
        rate = self.success_rate
        avg_ms = self.avg_latency_ms
        # Gentle latency penalty: 0ms -> 0.0, 10000ms -> 0.25 max penalty
        lat_pen = min(0.25, (avg_ms / 10000.0) * 0.25) if avg_ms > 0 else 0.0
        state_pen = 0.15 if self.state == "HALF_OPEN" else 0.0
        return round(max(0.0, min(1.0, rate - lat_pen - state_pen)), 4)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "state": self.state,
            "total_calls": self.total_calls,
            "success_calls": self.success_calls,
            "failure_calls": self.failure_calls,
            "consecutive_failures": self.consecutive_failures,
            "success_rate": self.success_rate,
            "avg_latency_ms": self.avg_latency_ms,
            "p95_latency_ms": self.p95_latency_ms,
            "health_score": self.health_score(),
            "last_error": self.last_error[:200],
            "last_success_ts": self.last_success_ts,
        }


class ProviderCircuitRegistry:
    """Thread-safe registry of provider health metrics and circuit breakers."""

    def __init__(self, failure_threshold: int = 3, recovery_timeout_s: float = 45.0):
        self.failure_threshold = max(1, int(failure_threshold))
        self.recovery_timeout_s = max(1.0, float(recovery_timeout_s))
        self._lock = threading.RLock()
        self._providers: dict[str, ProviderHealthState] = {}

    def _get(self, provider: str) -> Optional[ProviderHealthState]:
        key = (provider or "").strip().lower()
        if not key or _is_excluded(key):
            return None
        if key not in self._providers:
            self._providers[key] = ProviderHealthState(provider=key)
        return self._providers[key]

    def can_call(self, provider: str, now: Optional[float] = None) -> bool:
        with self._lock:
            st = self._get(provider)
            if st is None:
                return True
            if st.state == "CLOSED":
                return True
            ts = time.monotonic() if now is None else now
            if st.state == "OPEN" and (ts - st.opened_at) >= self.recovery_timeout_s:
                st.state = "HALF_OPEN"
                return True
            return st.state == "HALF_OPEN"

    def record_success(self, provider: str, latency_ms: float = 0.0) -> None:
        with self._lock:
            st = self._get(provider)
            if st is None:
                return
            st.total_calls += 1
            st.success_calls += 1
            st.consecutive_failures = 0
            st.state = "CLOSED"
            st.last_error = ""
            st.last_success_ts = time.time()
            if latency_ms >= 0:
                st.latencies_ms.append(float(latency_ms))

    def record_failure(self, provider: str, error: str = "", latency_ms: float = 0.0,
                       now: Optional[float] = None) -> None:
        with self._lock:
            st = self._get(provider)
            if st is None:
                return
            st.total_calls += 1
            st.failure_calls += 1
            st.consecutive_failures += 1
            st.last_error = str(error or "unknown error")[:200]
            if latency_ms > 0:
                st.latencies_ms.append(float(latency_ms))
            ts = time.monotonic() if now is None else now
            if st.consecutive_failures >= self.failure_threshold or st.state == "HALF_OPEN":
                st.state = "OPEN"
                st.opened_at = ts

    def health_score(self, provider: str) -> float:
        with self._lock:
            st = self._get(provider)
            return st.health_score() if st is not None else 1.0

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: v.to_dict() for k, v in sorted(self._providers.items())}

    def reset(self, provider: Optional[str] = None) -> None:
        with self._lock:
            if provider:
                self._providers.pop(provider.strip().lower(), None)
            else:
                self._providers.clear()


_DEFAULT_REGISTRY = ProviderCircuitRegistry()


def get_circuit_registry() -> ProviderCircuitRegistry:
    return _DEFAULT_REGISTRY


def compute_backoff_delay(
    attempt: int,
    base_delay: float = 0.4,
    max_delay: float = 8.0,
    jitter: bool = True,
) -> float:
    """Exponential backoff delay in seconds with optional bounded jitter."""
    exp = min(max_delay, base_delay * (2 ** max(0, int(attempt))))
    if not jitter:
        return round(exp, 4)
    return round(exp * random.uniform(0.75, 1.25), 4)


def retry_with_backoff(
    fn: Callable[[], T],
    *,
    max_retries: int = 2,
    base_delay: float = 0.4,
    max_delay: float = 6.0,
    provider: str = "",
    retry_if: Optional[Callable[[Exception], bool]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """
    Execute `fn` with bounded exponential backoff, jitter, and optional
    circuit-breaker recording. Never retries forever.
    """
    reg = _DEFAULT_REGISTRY
    if provider and not reg.can_call(provider):
        raise RuntimeError(f"Circuit open for provider '{provider}' — skipping call to avoid cascading failure.")

    last_exc: Optional[Exception] = None
    attempts = max(1, int(max_retries) + 1)
    for attempt in range(attempts):
        t0 = time.perf_counter()
        try:
            res = fn()
            dt = (time.perf_counter() - t0) * 1000.0
            if provider:
                reg.record_success(provider, dt)
            return res
        except Exception as exc:
            dt = (time.perf_counter() - t0) * 1000.0
            last_exc = exc
            if provider:
                reg.record_failure(provider, f"{type(exc).__name__}: {exc}", dt)
            should_retry = attempt < attempts - 1 and (retry_if(exc) if retry_if else True)
            if not should_retry:
                raise
            delay = compute_backoff_delay(attempt, base_delay=base_delay, max_delay=max_delay)
            sleep_fn(delay)
    assert last_exc is not None
    raise last_exc


class InFlightTaskGuard:
    """Prevents duplicate concurrent execution of identical commands/tasks."""

    def __init__(self, ttl_s: float = 120.0):
        self._ttl_s = max(1.0, float(ttl_s))
        self._lock = threading.Lock()
        self._active: dict[str, float] = {}

    @staticmethod
    def fingerprint(key: str) -> str:
        return hashlib.sha256((key or "").strip().lower().encode("utf-8")).hexdigest()[:20]

    def try_acquire(self, key: str) -> bool:
        fp = self.fingerprint(key)
        now = time.monotonic()
        with self._lock:
            # Prune expired entries
            stale = [k for k, ts in self._active.items() if (now - ts) > self._ttl_s]
            for k in stale:
                self._active.pop(k, None)
            if fp in self._active:
                return False
            self._active[fp] = now
            return True

    def release(self, key: str) -> None:
        fp = self.fingerprint(key)
        with self._lock:
            self._active.pop(fp, None)

    def active_count(self) -> int:
        with self._lock:
            return len(self._active)


class BoundedTaskExecutor:
    """Conservative, cancellable background executor sized for 8 GB RAM laptops."""

    def __init__(self, max_workers: int = _DEFAULT_MAX_WORKERS):
        self._max_workers = max(1, min(8, int(max_workers)))
        self._lock = threading.Lock()
        self._pool: Optional[ThreadPoolExecutor] = None
        self._futures: dict[str, Future] = {}

    def _ensure_pool(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(
                    max_workers=self._max_workers,
                    thread_name_prefix="mikey-worker",
                )
            return self._pool

    def submit(self, task_id: str, fn: Callable[..., T], *args: Any, **kwargs: Any) -> Future:
        pool = self._ensure_pool()
        fut = pool.submit(fn, *args, **kwargs)
        with self._lock:
            # Clean finished futures
            done = [k for k, f in self._futures.items() if f.done()]
            for k in done:
                self._futures.pop(k, None)
            self._futures[task_id] = fut
        return fut

    def cancel(self, task_id: str) -> bool:
        with self._lock:
            fut = self._futures.get(task_id)
        return fut.cancel() if fut is not None else False

    def shutdown(self, wait: bool = False) -> None:
        with self._lock:
            pool, self._pool = self._pool, None
            self._futures.clear()
        if pool is not None:
            pool.shutdown(wait=wait, cancel_futures=True)


_DEFAULT_GUARD = InFlightTaskGuard()
_DEFAULT_EXECUTOR = BoundedTaskExecutor()


def get_task_guard() -> InFlightTaskGuard:
    return _DEFAULT_GUARD


def get_task_executor() -> BoundedTaskExecutor:
    return _DEFAULT_EXECUTOR
