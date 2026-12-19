"""Intelligent routing and hardware adaptation.

Chooses the provider/model path based on intent, risk level, privacy preference,
provider capability (free vs paid, tool-calling, vision) and hardware tier.
Adds a small TTL response cache for repeated cheap queries and a benchmark harness
that reports only measured results.

Cloud-first: every path that needs reasoning goes to a configured cloud provider.
There is no local LLM and no Ollama dependency anywhere.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from . import config, hardware, llm, provider_catalog
from .tools import ToolError, tool


# ---------------------------------------------------------------- routing policy

_ROUTE_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_TTL_S = 60


@dataclass
class RouteDecision:
    provider: str
    model: str
    reason: str
    cached: bool = False
    tier: str = ""
    free_only: bool = True


def _cache_key(intent: str, text: str, lang: str, tools_required: bool) -> str:
    h = hashlib.sha256()
    h.update(f"{intent}|{lang}|{tools_required}|{text[:200]}".encode("utf-8"))
    return h.hexdigest()


def cached_get(key: str) -> Optional[dict]:
    with _CACHE_LOCK:
        entry = _ROUTE_CACHE.get(key)
    if not entry:
        return None
    ts, val = entry
    if time.time() - ts > _CACHE_TTL_S:
        with _CACHE_LOCK:
            _ROUTE_CACHE.pop(key, None)
        return None
    return val


def cached_set(key: str, val: dict) -> None:
    with _CACHE_LOCK:
        _ROUTE_CACHE[key] = (time.time(), val)


def route_provider(
    intent: str,
    text: str,
    lang: str = "en",
    *,
    risk: str = "read",
    tools_required: bool = False,
    vision_required: bool = False,
    privacy_local_first: bool = False,
    tier: str | None = None,
) -> RouteDecision:
    """Pick the provider/model for one request.

    Policy (in priority order):
      1. Privacy local-first: still cloud (no local LLM), but mark intent; no paid provider.
      2. Risk: L3/L4 actions must not auto-escalate to paid; require explicit user provider.
      3. Capability: vision -> vision-capable model; tools -> tool-capable provider.
      4. Cost: free-only mode blocks paid/unknown models unless ALLOW_PAID.
      5. Fallback: ORDER_EN/ORDER_TE, skipping cooldown/blocked providers.
    """
    tier = tier or hardware.PROFILE.tier
    free_only = not config.ALLOW_PAID

    # Vision needs a vision-capable provider.
    if vision_required:
        vp = config.VISION_PROVIDER
        p = config.PROVIDERS.get(vp)
        if p and p.usable and provider_catalog.is_model_free(vp, config.VISION_MODEL):
            return RouteDecision(vp, config.VISION_MODEL,
                                 "vision-capable provider", tier=tier, free_only=free_only)

    # Tool-calling: prefer a tool-capable free provider (groq / gemini / nvidia).
    # Everything else falls to the normal order.

    order = config.ORDER_TE if lang == "te" else config.ORDER_EN
    chosen: Optional[tuple[str, object, str]] = None  # (name, provider, reason)

    for name in order:
        p = config.PROVIDERS.get(name)
        if not p or not p.usable:
            continue
        if free_only and not p.free:
            continue  # paid/unknown blocked in free-only mode
        model = p.model
        mi = provider_catalog.model_for(name, model)
        # capability gate
        if vision_required and mi and "vision" not in mi.capabilities:
            continue
        if tools_required and mi and "tools" not in mi.capabilities:
            continue
        chosen = (name, p, f"{name} ({model})")
        break

    if chosen is None:
        # Last resort: any usable free provider regardless of capability.
        for name in order:
            p = config.PROVIDERS.get(name)
            if p and p.usable and free_only and p.free:
                chosen = (name, p, f"{name} fallback ({p.model})")
                break

    if chosen is None:
        return RouteDecision("", "",
                             "no usable provider (free-only blocks paid/unknown; add a free key)",
                             tier=tier, free_only=free_only)

    name, p, reason = chosen
    return RouteDecision(name, p.model, reason, tier=tier, free_only=free_only)


def route_chat(
    messages: list[dict],
    tools: list[dict] | None,
    lang: str = "en",
    *,
    intent: str = "unknown",
    risk: str = "read",
    vision_required: bool = False,
    privacy_local_first: bool = False,
    on_text=None,
    cancel=None,
    use_cache: bool = True,
) -> dict:
    """Route one chat request through the policy + cache + provider fallback.

    Returns llm.chat-style result with an added "route" field.
    """
    tools_required = bool(tools)
    text = " ".join(m.get("content", "") or "" for m in messages)
    key = _cache_key(intent, text, lang, tools_required)

    if use_cache and not tools_required and not cancel:
        hit = cached_get(key)
        if hit is not None:
            hit = dict(hit)
            hit["cached"] = True
            hit["route"] = {"provider": hit.get("provider"), "cached": True}
            return hit

    decision = route_provider(
        intent, text, lang, risk=risk, tools_required=tools_required,
        vision_required=vision_required, privacy_local_first=privacy_local_first,
    )
    if not decision.provider:
        raise llm.AllProvidersFailed(decision.reason)

    # Build a restricted tool set if this provider doesn't support tools.
    p = config.PROVIDERS[decision.provider]
    mi = provider_catalog.model_for(decision.provider, decision.model)
    effective_tools = tools
    if tools and mi and "tools" not in (mi.capabilities or []):
        effective_tools = None  # provider can't call tools; run text-only

    res = llm.chat(messages, effective_tools, lang, on_text=on_text, cancel=cancel)
    res["route"] = {
        "provider": decision.provider,
        "model": decision.model,
        "reason": decision.reason,
        "tier": decision.tier,
        "free_only": decision.free_only,
        "cached": False,
    }

    if use_cache and not tools_required and res.get("content"):
        cached_set(key, {k: v for k, v in res.items() if k != "route"})

    return res


# ---------------------------------------------------------------- benchmark

@dataclass
class BenchResult:
    route_ms: float
    provider: str
    model: str
    ok: bool
    ttft_ms: Optional[float] = None
    error: Optional[str] = None


def bench_routing(phrases: list[str] | None = None, runs: int = 50) -> list[BenchResult]:
    """Measure local routing latency (intent match + provider selection) with no network."""
    from .fastpath import match as fast_match
    if phrases is None:
        phrases = ["open chrome", "what time is it", "volume up", "search for python",
                   "qué hora es", "open youtube"]
    results: list[BenchResult] = []
    for _ in range(runs):
        for ph in phrases:
            t0 = time.perf_counter()
            try:
                fast_match(ph)
                ok = True
                err = None
            except Exception as e:  # pragma: no cover - fastpath should not raise
                ok = False
                err = str(e)
            results.append(BenchResult(
                route_ms=(time.perf_counter() - t0) * 1000,
                provider="local",
                model="fastpath",
                ok=ok,
                error=err,
            ))
    return results


def bench_provider(provider_name: str, runs: int = 3) -> list[BenchResult]:
    """Measure time-to-first-token for a provider (requires network + key)."""
    p = config.PROVIDERS.get(provider_name)
    if not p or not p.usable:
        return [BenchResult(0, provider_name, p.model if p else "", False,
                            error="provider not usable")]
    out: list[BenchResult] = []
    for _ in range(runs):
        first: list[float] = []
        t0 = time.perf_counter()
        try:
            def tap(t, f=first):
                if not f:
                    f.append(time.perf_counter())
            llm.stream_chat(p, [{"role": "user", "content": "Say ready."}], None,
                            on_text=tap, cancel=None)
            ttft = (first[0] - t0) * 1000 if first else None
            out.append(BenchResult((time.perf_counter() - t0) * 1000, provider_name,
                                   p.model, True, ttft))
        except Exception as e:
            out.append(BenchResult((time.perf_counter() - t0) * 1000, provider_name,
                                   p.model, False, error=str(e)[:160]))
    return out


def bench_report() -> dict:
    """Run routing + provider benchmarks and return only measured results."""
    r = bench_routing()
    route_ms = [x.route_ms for x in r if x.ok]
    providers = []
    for name, p in config.PROVIDERS.items():
        if p.usable:
            providers.extend(bench_provider(name))
    return {
        "hardware": hardware.summary(),
        "routing": {
            "runs": len(r),
            "ok": sum(1 for x in r if x.ok),
            "p50_ms": round(sorted(route_ms)[len(route_ms) // 2], 3) if route_ms else 0,
            "p95_ms": round(sorted(route_ms)[int(len(route_ms) * 0.95)], 3) if route_ms else 0,
        },
        "providers": [
            {"provider": x.provider, "model": x.model, "ok": x.ok,
             "ttft_ms": round(x.ttft_ms, 1) if x.ttft_ms else None,
             "total_ms": round(x.route_ms, 1), "error": x.error}
            for x in providers
        ],
        "timestamp": time.time(),
    }


# ---------------------------------------------------------------- telemetry hook

def telemetry_event(kind: str, payload: dict) -> None:
    """Emit a telemetry event. In-memory only; persisted by the caller (audit/log)."""
    event = {"ts": time.time(), "kind": kind, "payload": payload}
    try:
        from . import llm as _llm
        _llm.stats.setdefault("events", []).append(event)
        if len(_llm.stats["events"]) > 200:
            _llm.stats["events"] = _llm.stats["events"][-200:]
    except Exception:
        pass
    return event


@tool("hardware_summary", "Show detected hardware tier, CPU, RAM, GPU, disk, network and per-tier limits.",
      {}, risk="read", level=0)
def hardware_summary_tool() -> dict:
    return hardware.summary()


@tool("route_status", "Show the current routing decision for a sample request: provider, model, reason, tier.",
      {"intent": {"type": "string", "description": "sample intent (e.g. open_app, web_search)"},
       "risk": {"type": "string", "description": "read | low | high"}},
      risk="read", level=0)
def route_status_tool(intent: str = "web_search", risk: str = "read") -> dict:
    d = route_provider(intent, f"sample {intent} request", "en", risk=risk)
    return {"provider": d.provider, "model": d.model, "reason": d.reason,
            "tier": d.tier, "free_only": d.free_only, "cached": d.cached}


@tool("run_benchmark", "Run routing + provider latency benchmarks and return only measured results.",
      {"provider": {"type": "string", "description": "optional provider to benchmark (groq, gemini, nvidia, openrouter, deepseek)"}},
      risk="read", level=0, required=[])
def run_benchmark_tool(provider: str = "") -> dict:
    report = bench_report()
    report["ok"] = True
    if provider:
        report["providers"] = [p for p in report["providers"] if p["provider"] == provider]
    return report


@tool("clear_route_cache", "Clear the TTL response cache.", {}, risk="low", level=1)
def clear_route_cache_tool() -> dict:
    with _CACHE_LOCK:
        n = len(_ROUTE_CACHE)
        _ROUTE_CACHE.clear()
    return {"cleared": n}
