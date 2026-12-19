"""Non-secret user preferences (assistant name, etc.) in %APPDATA%\\JarvisAI\\prefs.json. Secrets never go here."""
from __future__ import annotations

import json
import os

from . import config

PATH = config.DATA_DIR / "prefs.json"


def load() -> dict:
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save(**kw) -> None:
    d = load()
    d.update(kw)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, PATH)
