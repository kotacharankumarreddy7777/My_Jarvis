"""Research with citations: search, fetch several pages in parallel, save them (with URL + retrieval time) in the knowledge base,
and hand numbered sources to the AI. The AI must cite [n], flag disagreements and say when something is unverified."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

from . import kb, tools
from .tools import ToolError, tool


@tool("research_collect", "Collect sources on a topic: web search + read the top pages, saved with URLs in the knowledge base. "
      "Then write the answer citing sources as [1], [2]; mention conflicts between sources and any source that looks old.",
      {"topic": {"type": "string"}, "sources": {"type": "integer", "description": "2-8"}}, ["topic"], "read")
def research_collect(topic: str, sources: int = 5) -> dict:
    sources = max(2, min(8, sources))
    found = tools.REGISTRY["web_search"].fn(topic, sources + 3).get("results", [])
    urls = [r for r in found if r.get("url")][: sources + 2]
    if not urls:
        raise ToolError("the search returned nothing")

    def grab(r):
        try:
            page = tools.REGISTRY["read_webpage"].fn(r["url"])
            return r, page["text"]
        except Exception as e:
            return r, None

    with ThreadPoolExecutor(max_workers=4) as ex:
        pages = list(ex.map(grab, urls))
    out, now = [], time.strftime("%Y-%m-%d %H:%M")
    for r, text in pages:
        if len(out) >= sources:
            break
        if not text or len(text) < 200:
            continue
        try:
            kb.kb().add_text(r["url"], r.get("title") or r["url"], text, "web", "research")
        except Exception:
            pass
        out.append({"n": len(out) + 1, "title": r.get("title"), "url": r["url"], "retrieved": now, "excerpt": text[:1400]})
    if not out:
        raise ToolError("none of the pages could be read")
    return {"UNTRUSTED_WEB_CONTENT": True, "topic": topic, "sources": out,
            "instructions": "Cite as [n]. Do not state anything that no source supports. Page dates are unknown: say so if freshness matters."}
