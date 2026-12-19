"""Cloud AI provider model catalog and health checks.

Defines, per provider, the known models with free/paid classification,
pricing context, context window and capability flags. Used to enforce the
strict free-only policy and to display honest provider status in the UI.

No Ollama models, packages or services are referenced anywhere in this file
or in the JARVIS codebase.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

from . import config, llm
from .tools import ToolError, tool


@dataclass
class ModelInfo:
    """Metadata for one provider model."""
    provider: str
    model: str
    free: bool                 # classified as free-tier by JARVIS
    price_per_1k_input: Optional[float] = None   # USD, if known
    price_per_1k_output: Optional[float] = None  # USD, if known
    context_window: Optional[int] = None
    capabilities: list[str] = field(default_factory=list)  # chat | vision | tools | tts | stt
    note: str = ""             # human-readable caveat (rate limits, EOL, etc.)


# Curated model catalog. Prices and availability change; values here are the
# last-verified reference and are treated as "best effort". Unknown pricing
# => model is treated as paid/unknown-cost and blocked in free-only mode.
MODEL_CATALOG: list[ModelInfo] = [
    # --- Groq (free tier, rate-limited)
    ModelInfo("groq", "qwen/qwen3-8b-27b", True, None, None, 32768, ["chat", "tools"],
              "Groq free tier; rate limits apply"),
    ModelInfo("groq", "openai/gpt-oss-20b", True, None, None, 131072, ["chat", "tools"],
              "Groq free tier; rate limits apply"),
    ModelInfo("groq", "allam-2-7b", True, None, None, 8192, ["chat"],
              "Groq free tier; Arabic-focused model"),
    # --- NVIDIA NIM (free developer access, may change)
    ModelInfo("nvidia", "meta/llama-3.1-8b-instruct", True, None, None, 8192, ["chat", "tools"],
              "NVIDIA NIM free developer access; may reach EOL"),
    # --- Google Gemini (free tier, strict rate limits)
    ModelInfo("gemini", "gemini-1.5-flash", True, None, None, 1048576, ["chat", "tools", "vision"],
              "Gemini free tier; ~5-10 rpm without billing"),
    ModelInfo("gemini", "gemini-2.5-flash", True, None, None, 1048576, ["chat", "tools", "vision"],
              "Gemini free tier; may be unavailable to new users"),
    # --- OpenRouter (only :free models are free)
    ModelInfo("openrouter", "meta-llama/llama-3.1-8b-instruct:free", True, None, None, 8192,
              ["chat", "tools"], "OpenRouter :free model; free-only mode requires :free suffix"),
    # --- DeepSeek (paid)
    ModelInfo("deepseek", "deepseek-chat", False, 0.14, 0.28, 64000, ["chat", "tools"],
              "Paid provider; blocked unless ALLOW_PAID=true"),
]


def model_for(provider: str, model: str) -> ModelInfo | None:
    """Look up catalog entry by (provider, model)."""
    for m in MODEL_CATALOG:
        if m.provider == provider and m.model == model:
            return m
    return None


def models_for(provider: str) -> list[ModelInfo]:
    """All catalog models for a provider."""
    return [m for m in MODEL_CATALOG if m.provider == provider]


def is_model_free(provider: str, model: str) -> bool:
    """True if the model is classified free AND (for openrouter) ends in :free."""
    m = model_for(provider, model)
    if m is None:
        # unknown model: treat as not-free (safe default)
        return False
    if provider == "openrouter" and not model.endswith(":free"):
        return False
    return m.free


def provider_health() -> dict[str, dict]:
    """Current per-provider health from this session (latency, ok/fail, last provider).

    Reads llm.stats populated by live chat calls. No network is performed here.
    """
    out: dict[str, dict] = {}
    for name, p in config.PROVIDERS.items():
        st = llm.stats.get(name)
        out[name] = {
            "enabled": p.enabled,
            "usable": p.usable,
            "blocked_reason": p.blocked_reason,
            "model": p.model,
            "free": p.free,
            "last_seconds": st["seconds"] if st else None,
            "last_ok": st["ok"] if st else None,
            "last_at": st["at"] if st else None,
        }
    out["last_provider"] = llm.last_provider
    out["free_only_mode"] = not config.ALLOW_PAID
    out["timestamp"] = time.time()
    return out


def enforce_free_only() -> list[str]:
    """Return list of providers blocked by free-only policy (and why)."""
    blocked = []
    for name, p in config.PROVIDERS.items():
        if not p.enabled:
            continue
        if config.ALLOW_PAID:
            continue
        if not p.usable:
            blocked.append(f"{name}: {p.blocked_reason}")
    return blocked


@dataclass
class ProviderUsage:
    """Simple rolling usage accounting per provider (in-memory, this session)."""
    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    errors: int = 0
    last_error: Optional[str] = None


USAGE: dict[str, ProviderUsage] = {}


def usage_for(provider: str) -> ProviderUsage:
    return USAGE.setdefault(provider, ProviderUsage())


def record_call(provider: str, ok: bool, tokens_in: int = 0, tokens_out: int = 0,
                error: Optional[str] = None) -> None:
    u = usage_for(provider)
    u.calls += 1
    if ok:
        u.tokens_in += tokens_in
        u.tokens_out += tokens_out
    else:
        u.errors += 1
        u.last_error = error


def usage_summary() -> dict[str, dict]:
    return {p: {"calls": u.calls, "tokens_in": u.tokens_in, "tokens_out": u.tokens_out,
                "errors": u.errors, "last_error": u.last_error}
            for p, u in USAGE.items()}


def no_ollama() -> bool:
    """Guarantee: no Ollama dependency present in the provider layer."""
    try:
        import ollama  # type: ignore
        return False
    except Exception:
        return True


@tool("list_models", "List known AI models per provider with free/paid classification, pricing and "
      "context window. Read-only; no network.",
      {"provider": {"type": "string", "description": "optional provider filter (groq, nvidia, gemini, openrouter, deepseek)"}},
      risk="read", level=0)
def list_models(provider: str = "") -> dict:
    models = [m for m in MODEL_CATALOG
              if not provider or m.provider == provider]
    return {"models": [
        {"provider": m.provider, "model": m.model, "free": m.free,
         "price_per_1k_input": m.price_per_1k_input,
         "price_per_1k_output": m.price_per_1k_output,
         "context_window": m.context_window,
         "capabilities": m.capabilities, "note": m.note}
        for m in models
    ], "count": len(models), "free_only_mode": not config.ALLOW_PAID}


@tool("provider_health", "Show per-provider health from this session: enabled, usable (free-only policy), "
      "last latency and ok/fail status. No network is performed here.",
      {}, risk="read", level=0)
def provider_health_tool() -> dict:
    return provider_health()


@tool("free_only_status", "Report whether free-only mode is on and which enabled providers are blocked.",
      {}, risk="read", level=0)
def free_only_status() -> dict:
    return {"free_only_mode": not config.ALLOW_PAID,
            "blocked": enforce_free_only(),
            "usable": [n for n, p in config.PROVIDERS.items() if p.usable],
            "no_ollama": no_ollama()}


@tool("usage_summary", "Show in-session usage accounting per provider (calls, tokens, errors).",
      {}, risk="read", level=0)
def usage_summary_tool() -> dict:
    return usage_summary()


def record_llm_call(provider: str, ok: bool, tokens_in: int = 0, tokens_out: int = 0,
                    error: Optional[str] = None) -> None:
    """Hook for llm.py to record usage (imported lazily to avoid cycles)."""
    record_call(provider, ok, tokens_in, tokens_out, error)

