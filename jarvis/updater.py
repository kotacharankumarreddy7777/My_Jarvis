"""Opt-in update check against the GitHub Releases API of the repo this build came from."""
from __future__ import annotations

import re

from . import __version__, config


def _ver(tag: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", tag)[:3]) or (0,)


def check() -> dict | None:
    """Return {'tag','url'} if a newer release exists, else None. Never raises."""
    repo = config.github_repo()
    if not repo or not config.UPDATE_CHECK:
        return None
    try:
        from . import llm
        r = llm.client().get(f"https://api.github.com/repos/{repo}/releases/latest", timeout=8,
                             headers={"Accept": "application/vnd.github+json", "User-Agent": "JARVIS-updater"})
        if r.status_code != 200:
            return None
        d = r.json()
        if _ver(d.get("tag_name", "")) > _ver(__version__):
            return {"tag": d["tag_name"], "url": d.get("html_url", f"https://github.com/{repo}/releases/latest")}
    except Exception:
        return None
    return None
