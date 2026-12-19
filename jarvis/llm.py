"""Cloud LLM layer: OpenAI-compatible streaming with automatic provider fallback.

Providers (Groq, DeepSeek, NVIDIA, OmniRoute) all speak the same /chat/completions protocol,
so one small streaming client covers them all. A failing provider is skipped for a short cooldown.
"""
from __future__ import annotations

import base64
import json
import logging
import threading
import time
from typing import Callable, Iterable

from . import config

log = logging.getLogger("jarvis.llm")


class ProviderError(Exception):
    pass


class AllProvidersFailed(Exception):
    pass


_client = None
_client_lock = threading.Lock()
_cooldown: dict[str, float] = {}
last_provider = ""
stats: dict[str, dict] = {}   # per-provider latency of the last request (shown in the UI)


def client():
    """One shared HTTP client so TLS connections are reused (this removes ~100-300 ms per request)."""
    global _client
    with _client_lock:
        if _client is None:
            import httpx
            _client = httpx.Client(
                limits=httpx.Limits(max_keepalive_connections=8, keepalive_expiry=300),
                timeout=httpx.Timeout(30.0, connect=6.0),
            )
        return _client


def _headers(p: config.Provider) -> dict:
    h = {"Content-Type": "application/json"}
    if p.key:
        h["Authorization"] = f"Bearer {p.key}"
    return h


def parse_sse(lines: Iterable[str], on_text: Callable[[str], None] | None = None,
              cancel: threading.Event | None = None) -> dict:
    """Assemble streamed chat-completion chunks into {'content': str, 'tool_calls': [...]}."""
    content: list[str] = []
    calls: dict[int, dict] = {}
    for line in lines:
        if cancel is not None and cancel.is_set():
            break
        if not line or not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError:
            continue
        choices = chunk.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        piece = delta.get("content")
        if piece:
            content.append(piece)
            if on_text:
                on_text(piece)
        for tc in delta.get("tool_calls") or []:
            slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args": ""})
            if tc.get("id"):
                slot["id"] = tc["id"]
            fn = tc.get("function") or {}
            if fn.get("name") and not slot["name"]:
                slot["name"] = fn["name"]
            if fn.get("arguments"):
                slot["args"] += fn["arguments"]
    tool_calls = [
        {"id": s["id"] or f"call_{i}", "type": "function",
         "function": {"name": s["name"], "arguments": s["args"] or "{}"}}
        for i, s in sorted(calls.items()) if s["name"]
    ]
    return {"content": "".join(content), "tool_calls": tool_calls}


def stream_chat(p: config.Provider, messages: list[dict], tools: list[dict] | None,
                on_text=None, cancel=None) -> dict:
    import httpx
    body = {"model": p.model, "messages": messages, "stream": True,
            "temperature": 0.3, "max_tokens": config.MAX_TOKENS}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    got_anything = [False]

    def tap(t):
        got_anything[0] = True
        if on_text:
            on_text(t)

    try:
        with client().stream("POST", p.base.rstrip("/") + "/chat/completions", headers=_headers(p),
                             json=body, timeout=httpx.Timeout(30.0, connect=6.0, read=12.0)) as r:
            if r.status_code != 200:
                raise ProviderError(f"{p.name} HTTP {r.status_code}: {r.read().decode('utf-8', 'ignore')[:200]}")
            return parse_sse(r.iter_lines(), tap, cancel)
    except httpx.HTTPError as e:
        if got_anything[0]:
            log.warning("stream from %s broke after output started: %s", p.name, e)
            return {"content": "", "tool_calls": [], "broken": True}
        raise ProviderError(f"{p.name} network error: {type(e).__name__}: {e}") from e


def chat(messages: list[dict], tools: list[dict] | None, lang: str = "en",
         on_text=None, cancel=None) -> dict:
    global last_provider
    order = config.ORDER_TE if lang == "te" else config.ORDER_EN
    errors: list[str] = []
    for name in order:
        p = config.PROVIDERS.get(name)
        if not p or not p.usable or _cooldown.get(name, 0) > time.time():
            continue
        t0 = time.time()
        try:
            res = stream_chat(p, messages, tools, on_text, cancel)
            res["provider"] = name
            last_provider = name
            stats[name] = {"seconds": round(time.time() - t0, 2), "at": time.time(), "ok": True}
            log.info("%s answered in %.2fs", name, time.time() - t0)
            try:
                from .provider_catalog import record_llm_call
                content_len = len(res.get("content", "") or "")
                record_llm_call(name, True, tokens_in=0, tokens_out=max(1, content_len // 4))
            except Exception:
                pass
            return res
        except ProviderError as e:
            errors.append(str(e))
            stats[name] = {"seconds": round(time.time() - t0, 2), "at": time.time(), "ok": False}
            log.warning("%s", e)
            _cooldown[name] = time.time() + (45 if " 429" in str(e) else 20)
            try:
                from .provider_catalog import record_llm_call
                record_llm_call(name, False, error=str(e)[:120])
            except Exception:
                pass
    if not errors:
        blocked = [f"{n} ({p.blocked_reason})" for n, p in config.PROVIDERS.items() if p.blocked_reason]
        extra = f" Blocked by free-only mode: {', '.join(blocked)}." if blocked else ""
        raise AllProvidersFailed("No usable provider. Open Settings and add a free API key (Groq, Gemini or NVIDIA)." + extra)
    raise AllProvidersFailed("All providers failed: " + " | ".join(errors))


def vision(question: str, jpeg: bytes) -> str:
    p = config.PROVIDERS.get(config.VISION_PROVIDER)
    if not p or not p.enabled:
        raise ProviderError(f"Vision provider '{config.VISION_PROVIDER}' has no API key.")
    b64 = base64.b64encode(jpeg).decode()
    body = {"model": config.VISION_MODEL, "max_tokens": 500, "temperature": 0.2, "messages": [{
        "role": "user", "content": [
            {"type": "text", "text": question},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}]}]}
    r = client().post(p.base.rstrip("/") + "/chat/completions", headers=_headers(p), json=body, timeout=40)
    if r.status_code != 200:
        raise ProviderError(f"vision HTTP {r.status_code}: {r.text[:200]}")
    return r.json()["choices"][0]["message"]["content"]


def warmup() -> None:
    """Open TLS connections in the background so the first real command is fast."""
    def hit(p):
        try:
            client().get(p.base.rstrip("/") + "/models", headers=_headers(p), timeout=5)
        except Exception:
            pass
    for p in config.PROVIDERS.values():
        if p.usable:
            threading.Thread(target=hit, args=(p,), daemon=True).start()


def enabled_providers() -> list[str]:
    return [n for n, p in config.PROVIDERS.items() if p.usable]
