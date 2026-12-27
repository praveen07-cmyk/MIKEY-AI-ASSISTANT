"""
Local LLM client for MARK XL.

Supports two backends — selected via  "llm_provider"  in config/api_keys.json:

  "llm_provider": "ollama"   (default)
        Uses Ollama's native /api/chat endpoint.
        Download: https://ollama.com
        Default port: 11434

  "llm_provider": "openai"
        Uses any OpenAI-compatible server: LM Studio, Jan, LocalAI,
        llama.cpp server, vLLM, etc.
        LM Studio download: https://lmstudio.ai   (default port: 1234)
        Set  "llm_url": "http://localhost:1234"  in config.
        Note: tool-calling support depends on the model; use a model that
        supports function/tool calls (e.g. Qwen2.5, Llama-3.1, Mistral).
"""
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Generator

import requests

_HTTP_SESSION_LOCK = threading.Lock()
_HTTP_SESSION: requests.Session | None = None
_CFG_CACHE_LOCK = threading.Lock()
_CFG_CACHE_DATA: dict | None = None
_CFG_CACHE_MTIME: float = -1.0


def _get_http_session() -> requests.Session:
    """Shared keep-alive HTTP session to avoid repeated TCP/TLS handshakes."""
    global _HTTP_SESSION
    with _HTTP_SESSION_LOCK:
        if _HTTP_SESSION is None:
            _HTTP_SESSION = requests.Session()
        return _HTTP_SESSION

# Matches a sentence boundary: [.!?] followed by whitespace, or a blank line.
# Avoids splitting on decimals (3.5) because those have no space after the dot.
_SENT_END = re.compile(r'(?<=[.!?])\s+|(?<=\n)\s*\n')

def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR    = get_base_dir()
CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"

_DEFAULTS = {
    "llm_url":      "http://localhost:11434",
    "llm_model":    "llama3.2",
    "llm_provider": "ollama",   # "ollama" | "openai"
}


def get_llm_provider() -> str:
    """Returns 'ollama' or 'openai' (covers LM Studio, LocalAI, Jan, etc.)."""
    raw = _load_config().get("llm_provider", "ollama").strip().lower()
    return "openai" if raw in ("openai", "lmstudio", "localai", "jan", "llamacpp") else "ollama"


def _load_config() -> dict:
    """mtime-cached read of config/api_keys.json to avoid redundant disk I/O."""
    global _CFG_CACHE_DATA, _CFG_CACHE_MTIME
    try:
        mtime = CONFIG_PATH.stat().st_mtime
        with _CFG_CACHE_LOCK:
            if _CFG_CACHE_DATA is not None and mtime == _CFG_CACHE_MTIME:
                return _CFG_CACHE_DATA
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        with _CFG_CACHE_LOCK:
            _CFG_CACHE_DATA = data if isinstance(data, dict) else {}
            _CFG_CACHE_MTIME = mtime
            return _CFG_CACHE_DATA
    except Exception:
        return {}


def ensure_ollama_running(timeout: int = 15) -> bool:
    """
    For Ollama: ping /api/tags; auto-launch 'ollama serve' if not running.
    For OpenAI-compatible providers: just ping /v1/models (server must be started manually).
    Returns True if the LLM server is reachable.
    """
    url, _   = get_llm_settings()
    provider = get_llm_provider()

    if provider == "openai":
        # OpenAI-compatible servers (LM Studio, LocalAI, etc.) must be started
        # by the user — we just check if they're reachable.
        health = f"{url}/v1/models"
        try:
            ok = _get_http_session().get(health, timeout=5).status_code == 200
            if ok:
                print(f"[LLM] OpenAI-compatible server reachable at {url}")
            else:
                print(f"[LLM] Server at {url} returned non-200.  Is it running?")
            return ok
        except Exception as e:
            print(
                f"[LLM] Cannot reach OpenAI-compatible server at {url}.\n"
                "      Make sure LM Studio / LocalAI / Jan is running and the server is started."
            )
            return False

    # ── Ollama ──────────────────────────────────────────────────────────────
    health = f"{url}/api/tags"

    def _is_up() -> bool:
        try:
            return _get_http_session().get(health, timeout=3).status_code == 200
        except Exception:
            return False

    if _is_up():
        return True

    print("[LLM] Ollama not running — launching via offline_mode.start_ollama_server()…")
    try:
        from core.offline_mode import start_ollama_server
        ok, msg = start_ollama_server(url=url, timeout=float(timeout))
        print(f"[LLM] {msg}")
        return ok
    except Exception as e:
        print(f"[LLM] Could not launch Ollama: {e}")
        return False


def warmup_model(system_prompt: str | None = None) -> bool:
    """
    Pre-load the model AND prime Ollama's KV prefix cache.

    Why the system_prompt matters
    ─────────────────────────────
    Ollama caches the KV attention state of the prompt prefix across requests.
    If warmup includes the same system prompt that real requests will use, Ollama
    evaluates those tokens ONCE at startup.  Every subsequent request only needs
    to evaluate the small delta (user message ± time context) instead of the full
    300-500 token system prompt → drops first-token latency from ~17 s to <1 s.

    Pass the *static* part of the system prompt (the JARVIS protocol text, without
    timestamps or per-minute context) so the prefix stays valid across calls.
    """
    url, model = get_llm_settings()
    provider   = get_llm_provider()
    print(f"[LLM] Warming up '{model}' ({provider})…")

    messages: list[dict] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": "hi"})

    if provider == "openai":
        # OpenAI-compatible: just fire a minimal request to ensure the model is loaded.
        # No keep_alive or KV-cache priming available — server manages this internally.
        payload = {
            "model":      model,
            "messages":   messages,
            "stream":     False,
            "max_tokens": 1,
        }
        try:
            resp = _get_http_session().post(f"{url}/v1/chat/completions", json=payload, timeout=180)
            resp.raise_for_status()
            print(f"[LLM] '{model}' ready (OpenAI-compatible server).")
            return True
        except Exception as e:
            print(f"[LLM] Warmup failed (non-fatal): {e}")
            return False

    # ── Ollama ──────────────────────────────────────────────────────────────
    payload = {
        "model":      model,
        "messages":   messages,
        "stream":     False,
        "keep_alive": -1,
        # num_gpu:99 → push ALL transformer layers to GPU (Ollama caps at available)
        # This is safe even without a GPU — Ollama silently ignores if n_gpu_layers=0
        "options":    {"num_predict": 1, "num_gpu": 99},
    }
    try:
        resp = _get_http_session().post(f"{url}/api/chat", json=payload, timeout=180)
        resp.raise_for_status()
        print(f"[LLM] '{model}' loaded and KV cache primed.")
        return True
    except Exception as e:
        print(f"[LLM] Warmup failed (non-fatal): {e}")
        return False


def check_model_available(log: Callable | None = None) -> bool:
    """
    Returns True if the configured model is already pulled in Ollama.
    Logs an actionable warning (to console + optional UI callback) if not.
    Always returns True for non-Ollama providers (cannot inspect their model list).
    """
    if get_llm_provider() != "ollama":
        return True

    url, model = get_llm_settings()
    try:
        resp = _get_http_session().get(f"{url}/api/tags", timeout=5)
        resp.raise_for_status()
        pulled = [m.get("name", "") for m in resp.json().get("models", [])]
        model_base = model.split(":")[0]
        found = any(
            m == model or m == model_base or m.startswith(model_base + ":")
            for m in pulled
        )
        if not found:
            available = ", ".join(pulled) if pulled else "none"
            warn = (
                f"WRN: Model '{model}' is not pulled in Ollama.\n"
                f"     Available: {available}\n"
                f"     Fix: ollama pull {model}"
            )
            print(warn)
            if log:
                log(f"WRN: '{model}' not found — run: ollama pull {model}")
        return found
    except Exception:
        return True   # Ollama might still be starting up; non-blocking


def get_llm_settings() -> tuple[str, str]:
    """Returns (base_url, model_name)."""
    cfg   = _load_config()
    url   = cfg.get("llm_url",   _DEFAULTS["llm_url"]).rstrip("/")
    model = cfg.get("llm_model", _DEFAULTS["llm_model"])
    return url, model


def _get_auto_mode() -> dict:
    """Delegate Offline/Online routing strictly to `core.offline_mode`."""
    try:
        from core.offline_mode import select_active_mode
        return select_active_mode().to_dict()
    except Exception as e:
        return {"mode": "online", "provider": "openrouter", "model": "openrouter/free", "reason": str(e)}


def _call_online_fallback(messages: list, timeout: int = 35) -> tuple[bool, str, str]:
    """
    Supervised online chat fallback reusing existing MIKEY integrations:
      - Selects provider ordering via `MasterSupervisor` + `ProviderCircuitRegistry`
      - Skips circuit-open providers automatically
      - Never includes ElevenLabs in LLM provider ranking
      - Records real success/failure latency to the circuit breaker
      - Runs selective `verify_response()` on non-simple replies with at most one
        bounded fallback attempt to the next healthy provider
    Preserves Privacy Shield before any external transmission.
    Returns (ok, text, provider_or_error).
    """
    try:
        from core.privacy_shield import scan_text as _ps_scan
        joined = "\n".join(str(m.get("content") or "") for m in messages if isinstance(m, dict))
        ps = _ps_scan(joined, source="llm_client")
        if ps.blocked:
            return False, "", ps.alert
    except Exception:
        pass

    # Extract last user message for supervisor planning & selective verification
    last_user = ""
    for m in reversed(messages or []):
        if isinstance(m, dict) and str(m.get("role", "")).lower() == "user" and m.get("content"):
            last_user = str(m["content"]).strip()
            break

    # Default ordering: OpenRouter -> Gemini (ElevenLabs strictly excluded)
    provider_order = ["openrouter", "gemini"]
    needs_verify = False
    is_research = False
    reg = None
    try:
        from core.master_supervisor import get_master_supervisor
        from core.stability_engine import get_circuit_registry
        reg = get_circuit_registry()
        sp = get_master_supervisor().plan(last_user, internet_available=True, ollama_available=False)
        needs_verify = bool(sp.needs_verification)
        is_research = (sp.agent == "research")
        planned = [sp.model_choice.provider] + [p for p, _ in sp.model_choice.fallbacks]
        ordered = [p for p in planned if p in ("openrouter", "gemini")]
        for p in ("openrouter", "gemini"):
            if p not in ordered and reg.can_call(p):
                ordered.append(p)
        if ordered:
            provider_order = ordered
    except Exception:
        pass

    def _invoke(prov: str) -> tuple[bool, str, str]:
        t0 = time.perf_counter()
        if prov == "openrouter":
            try:
                from core.ai_dev_hub import _get_provider_key, _read_dotenv_key, call_openrouter_chat
                import os
                key = _get_provider_key("openrouter")
                if not key:
                    return False, "", "openrouter: no API key"
                model = (os.environ.get("OPENROUTER_MODEL") or _read_dotenv_key("OPENROUTER_MODEL") or "nvidia/nemotron-3.5-super-vl:free").strip()
                base = (os.environ.get("OPENROUTER_BASE_URL") or _read_dotenv_key("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1").rstrip("/")
                res = call_openrouter_chat(
                    messages=messages,
                    key=key,
                    model=model,
                    base_url=base,
                    max_tokens=384,
                    timeout=float(min(timeout, 45)),
                    max_empty_retries=2,
                )
                # Automatic secondary free-model fallback before failing over to Gemini
                if not (res.get("ok") and str(res.get("text") or "").strip()) and model != "openrouter/free":
                    res = call_openrouter_chat(
                        messages=messages,
                        key=key,
                        model="openrouter/free",
                        base_url=base,
                        max_tokens=384,
                        timeout=float(min(timeout, 45)),
                        max_empty_retries=1,
                    )
                dt = (time.perf_counter() - t0) * 1000.0
                if res.get("ok") and str(res.get("text") or "").strip():
                    if reg is not None:
                        reg.record_success("openrouter", dt)
                    try:
                        from core.provider_failover import record_active_provider
                        record_active_provider("openrouter", str(res.get("model") or model), False)
                    except Exception:
                        pass
                    return True, str(res["text"]).strip(), "openrouter"
                err = str(res.get("error") or res.get("error_code") or "empty")
                if reg is not None:
                    reg.record_failure("openrouter", err, dt)
                return False, "", f"openrouter: {err}"
            except Exception as e:
                dt = (time.perf_counter() - t0) * 1000.0
                if reg is not None:
                    reg.record_failure("openrouter", f"{type(e).__name__}: {e}", dt)
                return False, "", f"openrouter: {type(e).__name__}"

        if prov == "gemini":
            try:
                from core import gemini
                prompt = "\n\n".join(
                    f"{m.get('role', 'user').upper()}: {m.get('content', '')}"
                    for m in messages if isinstance(m, dict) and m.get("content")
                )
                out = gemini.text(prompt, tier=gemini.FAST)
                dt = (time.perf_counter() - t0) * 1000.0
                if out and str(out).strip():
                    if reg is not None:
                        reg.record_success("gemini", dt)
                    try:
                        from core.provider_failover import record_active_provider
                        record_active_provider("gemini", "gemini-fast", True)
                    except Exception:
                        pass
                    return True, str(out).strip(), "gemini"
                if reg is not None:
                    reg.record_failure("gemini", "empty response", dt)
                return False, "", "gemini: empty response"
            except Exception as e:
                dt = (time.perf_counter() - t0) * 1000.0
                if reg is not None:
                    reg.record_failure("gemini", f"{type(e).__name__}: {e}", dt)
                return False, "", f"gemini: {type(e).__name__}"

        return False, "", f"{prov}: unsupported provider"

    errors: list[str] = []
    best_unverified: tuple[str, str] | None = None
    for prov in provider_order:
        if reg is not None and not reg.can_call(prov):
            errors.append(f"{prov}: circuit open (skipped)")
            continue
        ok, text, info = _invoke(prov)
        if not ok:
            errors.append(info)
            continue
        # Selective verification on non-simple responses
        if needs_verify or "```" in text:
            try:
                from core.accuracy_engine import verify_response
                vr = verify_response(
                    last_user,
                    text,
                    require_sources=is_research,
                    skip_simple=not needs_verify,
                )
                if not vr.valid:
                    # Privacy shield or syntax issue — keep redacted fallback and try next healthy provider once
                    if best_unverified is None:
                        best_unverified = (vr.redacted_response or text, prov)
                    errors.append(f"{prov}: verification failed ({'; '.join(vr.issues[:2])})")
                    continue
                return True, vr.redacted_response or text, prov
            except Exception:
                return True, text, prov
        return True, text, prov

    if best_unverified is not None:
        return True, best_unverified[0], f"{best_unverified[1]} (unverified)"
    return False, "", " | ".join(errors) or "Online fallback failed."


def call_llm(
    messages: list,
    tools:    list | None = None,
    timeout:  int = 120,
) -> dict:
    """
    Non-streaming chat request.  Uses `core.offline_mode.select_active_mode()`
    to route to local Ollama (when E: is healthy & Ollama ready) or online
    fallback (OpenRouter -> Gemini).

    Returns:
        {"content": str, "tool_calls": list}
    """
    url, model = get_llm_settings()
    provider   = get_llm_provider()

    if provider == "ollama":
        dec = _get_auto_mode()
        inet_up = dec.get("internet_available", True)
        if dec.get("mode") != "offline":
            ok, txt, info = _call_online_fallback(messages, timeout=min(timeout, 45))
            if ok:
                return {"content": txt, "tool_calls": []}
            raise RuntimeError(f"Online fallback failed ({dec.get('reason', '')}): {info}")
        # Strictly offline: NEVER call cloud APIs. Use local Ollama directly.
        if not dec.get("ollama_running"):
            if not ensure_ollama_running(timeout=12):
                raise RuntimeError(
                    "Offline — Local AI Unavailable. Start Ollama from E:\\Ollama\\ollama.exe (or click Start Ollama)."
                )
        if model == _DEFAULTS["llm_model"] and dec.get("model"):
            model = str(dec["model"])
        elif model == _DEFAULTS["llm_model"]:
            model = "qwen2.5:3b"
        _ = inet_up

    if provider == "openai":
        endpoint = f"{url}/v1/chat/completions"
        payload: dict = {
            "model":      model,
            "messages":   messages,
            "stream":     False,
            "max_tokens": 150,
        }
        if tools:
            payload["tools"]       = tools
            payload["tool_choice"] = "auto"
        try:
            resp = _get_http_session().post(endpoint, json=payload, timeout=timeout)
            resp.raise_for_status()
            choice = resp.json().get("choices", [{}])[0]
            msg    = choice.get("message", {})
            # OpenAI tool_calls format → normalise to Ollama-style
            raw_tc  = msg.get("tool_calls") or []
            tc_list = [
                {
                    "id":       t.get("id", ""),
                    "function": {
                        "name":      t["function"]["name"],
                        "arguments": (
                            json.loads(t["function"]["arguments"])
                            if isinstance(t["function"].get("arguments"), str)
                            else t["function"].get("arguments", {})
                        ),
                    },
                }
                for t in raw_tc
            ]
            return {
                "content":    (msg.get("content") or "").strip(),
                "tool_calls": tc_list,
            }
        except Exception as e:
            raise RuntimeError(f"OpenAI-compatible LLM call failed: {e}")

    # ── Ollama ──────────────────────────────────────────────────────────────
    endpoint = f"{url}/api/chat"
    payload = {
        "model":      model,
        "messages":   messages,
        "stream":     False,
        "keep_alive": -1,
        "options":    {"num_predict": 150, "num_gpu": 99},
    }
    if tools:
        payload["tools"] = tools

    try:
        resp = _get_http_session().post(endpoint, json=payload, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        msg  = data.get("message", {})
        return {
            "content":    (msg.get("content") or "").strip(),
            "tool_calls": msg.get("tool_calls") or [],
        }
    except requests.exceptions.ConnectionError as e:
        dec_err = _get_auto_mode()
        if not dec_err.get("internet_available", True):
            raise RuntimeError(
                "Offline — Local AI Unavailable. Start Ollama from E:\\Ollama\\ollama.exe (no cloud API called)."
            )
        print(f"[LLM] ConnectionError — trying online fallback… ({e})")
        ok, txt, info = _call_online_fallback(messages, timeout=min(timeout, 45))
        if ok:
            return {"content": txt, "tool_calls": []}
        raise RuntimeError(f"Cannot connect to Ollama at {url} and online fallback failed: {info}")
    except requests.exceptions.Timeout:
        raise RuntimeError("Ollama request timed out after 120 s.")
    except requests.exceptions.HTTPError as e:
        print(f"[LLM] HTTPError: {e.response.status_code} — {e.response.text[:200]}")
        raise RuntimeError(f"Ollama HTTP error: {e.response.status_code}")
    except Exception as e:
        print(f"[LLM] Unexpected error: {type(e).__name__}: {e}")
        raise RuntimeError(f"LLM call failed: {e}")


def call_llm_text(
    prompt:  str,
    system:  str | None = None,
    model:   str | None = None,
    timeout: int = 120,
) -> str:
    """
    Simple text-only generation (no tools).
    Used by planner, executor, error_handler, code_helper, dev_agent.
    """
    url, default_model = get_llm_settings()
    endpoint = f"{url}/api/chat"
    m        = model or default_model

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    dec = _get_auto_mode()
    if dec.get("mode") != "offline":
        ok, txt, info = _call_online_fallback(messages, timeout=min(timeout, 45))
        if ok:
            return txt
        raise RuntimeError(f"Online fallback failed ({dec.get('reason', '')}): {info}")
    if m == _DEFAULTS["llm_model"] and dec.get("model"):
        m = str(dec["model"])

    payload = {"model": m, "messages": messages, "stream": False, "keep_alive": -1, "options": {"num_predict": 600}}

    try:
        resp = _get_http_session().post(endpoint, json=payload, timeout=timeout)
        resp.raise_for_status()
        return (resp.json().get("message", {}).get("content") or "").strip()
    except requests.exceptions.ConnectionError:
        if not dec.get("internet_available", True):
            raise RuntimeError(
                "Offline — Local AI Unavailable. Start Ollama from E:\\Ollama\\ollama.exe (no cloud API called)."
            )
        ok, txt, info = _call_online_fallback(messages, timeout=min(timeout, 45))
        if ok:
            return txt
        raise RuntimeError(
            f"Cannot connect to Ollama at {url} and online fallback failed: {info}"
        )
    except Exception as e:
        raise RuntimeError(f"LLM text call failed: {e}")


def _stream_openai(
    messages: list,
    tools:    list | None,
    timeout:  int,
) -> Generator[dict, None, None]:
    """
    Streaming backend for OpenAI-compatible servers (LM Studio, LocalAI, Jan…).

    Parses Server-Sent Events (SSE) and accumulates streaming tool-call fragments
    so the output format is identical to the Ollama backend.
    """
    url, model = get_llm_settings()
    endpoint   = f"{url}/v1/chat/completions"

    payload: dict = {
        "model":      model,
        "messages":   messages,
        "stream":     True,
        "max_tokens": 150,
    }
    if tools:
        payload["tools"]       = tools
        payload["tool_choice"] = "auto"

    try:
        with _get_http_session().post(endpoint, json=payload, timeout=timeout, stream=True) as resp:
            resp.raise_for_status()
            full_content = ""
            buf          = ""
            # tool_call fragments: index → {"id", "function": {"name", "arguments"}}
            tc_fragments: dict[int, dict] = {}

            for raw in resp.iter_lines():
                if not raw:
                    continue
                # SSE lines look like: b"data: {...}" or b"data: [DONE]"
                line = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue

                choice = chunk.get("choices", [{}])[0]
                delta  = choice.get("delta", {})
                text   = delta.get("content") or ""

                full_content += text
                buf          += text

                # Accumulate sentence boundaries for streaming TTS
                while True:
                    m = _SENT_END.search(buf)
                    if not m:
                        break
                    sentence = buf[: m.start() + 1].strip()
                    buf      = buf[m.end():]
                    if sentence:
                        yield {"type": "sentence", "text": sentence}

                # Accumulate streaming tool-call fragments
                for tc in (delta.get("tool_calls") or []):
                    idx = tc.get("index", 0)
                    if idx not in tc_fragments:
                        tc_fragments[idx] = {"id": "", "function": {"name": "", "arguments": ""}}
                    frag = tc_fragments[idx]
                    frag["id"] = frag["id"] or tc.get("id", "")
                    fn = tc.get("function", {})
                    frag["function"]["name"]      += fn.get("name") or ""
                    frag["function"]["arguments"] += fn.get("arguments") or ""

                finish = choice.get("finish_reason")
                if finish in ("stop", "tool_calls", "length"):
                    break

            # Flush any trailing content
            if buf.strip():
                yield {"type": "sentence", "text": buf.strip()}

            # Parse accumulated tool-call argument strings → dicts
            tool_calls: list = []
            for idx in sorted(tc_fragments):
                frag = tc_fragments[idx]
                args = frag["function"]["arguments"]
                try:
                    args = json.loads(args)
                except Exception:
                    pass   # leave as raw string; _execute_tool handles it
                tool_calls.append({
                    "id":       frag["id"],
                    "function": {"name": frag["function"]["name"], "arguments": args},
                })

            yield {
                "type":       "done",
                "content":    full_content.strip(),
                "tool_calls": tool_calls,
            }

    except requests.exceptions.ConnectionError:
        raise RuntimeError(
            f"Cannot reach OpenAI-compatible server at {url}.\n"
            "Make sure LM Studio / LocalAI / Jan is running and the server is started."
        )
    except requests.exceptions.Timeout:
        raise RuntimeError("OpenAI-compatible stream timed out.")
    except requests.exceptions.HTTPError as e:
        raise RuntimeError(f"OpenAI-compatible HTTP error: {e.response.status_code}")
    except Exception as e:
        raise RuntimeError(f"OpenAI-compatible stream failed: {e}")


def call_llm_stream(
    messages: list,
    tools:    list | None = None,
    timeout:  int = 120,
) -> Generator[dict, None, None]:
    """
    Streaming chat request.  Routes to Ollama or OpenAI-compatible backend.

    Yields:
        {"type": "sentence", "text": str}   — each complete sentence as it arrives
        {"type": "done", "content": str, "tool_calls": list}  — when stream ends

    Sentences are split on [.!?] + whitespace so TTS can start immediately.
    Tool calls always appear in the final "done" event.
    """
    provider = get_llm_provider()
    if provider == "openai":
        yield from _stream_openai(messages, tools, timeout)
        return

    dec = _get_auto_mode()
    if dec.get("mode") != "offline":
        ok, txt, info = _call_online_fallback(messages, timeout=min(timeout, 45))
        if ok:
            for sent in _SENT_END.split(txt):
                s = sent.strip()
                if s:
                    yield {"type": "sentence", "text": s}
            yield {"type": "done", "content": txt, "tool_calls": []}
            return
        raise RuntimeError(f"Online fallback failed ({dec.get('reason', '')}): {info}")

    url, model = get_llm_settings()
    if model == _DEFAULTS["llm_model"] and dec.get("model"):
        model = str(dec["model"])
    endpoint   = f"{url}/api/chat"

    payload: dict = {
        "model":      model,
        "messages":   messages,
        "stream":     True,
        "keep_alive": -1,
        # 150 tokens ≈ 100 words ≈ 3-4 sentences — enough for any voice reply.
        # num_gpu:99 pushes all layers to GPU; num_thread removed (Ollama auto-tunes).
        "options":    {"num_predict": 150, "num_gpu": 99},
    }
    if tools:
        payload["tools"] = tools

    def _do_stream() -> Generator[dict, None, None]:
        with _get_http_session().post(endpoint, json=payload, timeout=timeout, stream=True) as resp:
            resp.raise_for_status()
            full_content = ""
            tool_calls:  list = []
            buf          = ""

            for raw in resp.iter_lines():
                if not raw:
                    continue
                try:
                    chunk = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                msg   = chunk.get("message", {})
                delta = msg.get("content") or ""

                full_content += delta
                buf          += delta

                # Yield complete sentences as they accumulate
                while True:
                    m = _SENT_END.search(buf)
                    if not m:
                        break
                    sentence = buf[: m.start() + 1].strip()
                    buf      = buf[m.end() :]
                    if sentence:
                        yield {"type": "sentence", "text": sentence}

                tc = msg.get("tool_calls")
                if tc:
                    tool_calls.extend(tc)

                if chunk.get("done"):
                    if buf.strip():
                        yield {"type": "sentence", "text": buf.strip()}

                    yield {
                        "type":       "done",
                        "content":    full_content.strip(),
                        "tool_calls": tool_calls,
                    }
                    return

    try:
        yield from _do_stream()
    except requests.exceptions.ConnectionError as e:
        print(f"[LLM] Stream ConnectionError — trying to restart Ollama… ({e})")
        if ensure_ollama_running():
            yield from _do_stream()
            return
        raise RuntimeError(
            f"Cannot connect to Ollama at {url}. "
            "Make sure Ollama is installed and run: ollama serve"
        )
    except requests.exceptions.Timeout:
        raise RuntimeError("Ollama stream timed out.")
    except requests.exceptions.HTTPError as e:
        raise RuntimeError(f"Ollama HTTP error: {e.response.status_code}")
    except Exception as e:
        print(f"[LLM] Stream error: {type(e).__name__}: {e}")
        raise RuntimeError(f"LLM stream failed: {e}")
