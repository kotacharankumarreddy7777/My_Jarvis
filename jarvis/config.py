"""Central configuration. Keys come from the .env file next to run.py (or real environment variables)."""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path

import sys

ROOT = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        v = re.sub(r"\s+#.*$", "", v).strip()  # strip inline comments
        if k and v and not os.environ.get(k):  # real environment variables win
            os.environ[k] = v


_load_dotenv(ROOT / ".env")


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def env_bool(name: str, default: bool) -> bool:
    v = env(name)
    return default if not v else v.lower() in ("1", "true", "yes", "on")


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


DATA_DIR = Path(env("JARVIS_DATA_DIR") or (Path(os.environ.get("APPDATA") or Path.home()) / "JarvisAI"))
DATA_DIR.mkdir(parents=True, exist_ok=True)


@dataclass
class Provider:
    name: str
    base: str
    key: str
    model: str
    free: bool = False          # classified as free-tier by JARVIS (see README, "Free-only mode")
    label: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.key) or (self.name == "omniroute" and bool(env("OMNIROUTE_BASE_URL")))

    @property
    def usable(self) -> bool:
        """Enabled AND allowed by the cost policy. In free-only mode paid/unknown-cost providers are blocked."""
        if not self.enabled:
            return False
        if ALLOW_PAID:
            return True
        if self.name == "openrouter" and not self.model.endswith(":free"):
            return False        # OpenRouter is only free for ':free' models
        return self.free

    @property
    def blocked_reason(self) -> str:
        if self.enabled and not self.usable:
            if self.name == "openrouter":
                return "model is not a ':free' model"
            return "paid or unknown-cost provider (set ALLOW_PAID=true to allow)"
        return ""


ALLOW_PAID = env_bool("ALLOW_PAID", False)


def _k(var: str, name: str) -> str:
    from . import keys
    return env(var) or keys.get(name)


PROVIDERS: dict[str, Provider] = {
    "groq": Provider("groq", "https://api.groq.com/openai/v1", _k("GROQ_API_KEY", "groq"),
                     env("GROQ_MODEL", "llama-3.3-70b-versatile"), True, "Groq (free tier)"),
    "nvidia": Provider("nvidia", "https://integrate.api.nvidia.com/v1", _k("NVIDIA_API_KEY", "nvidia"),
                       env("NVIDIA_MODEL", "meta/llama-3.3-70b-instruct"),
                       env_bool("NVIDIA_FREE", True), "NVIDIA NIM (free developer access)"),
    "gemini": Provider("gemini", "https://generativelanguage.googleapis.com/v1beta/openai",
                       _k("GEMINI_API_KEY", "gemini"), env("GEMINI_MODEL", "gemini-2.5-flash"), True,
                       "Google Gemini (free tier)"),
    "openrouter": Provider("openrouter", "https://openrouter.ai/api/v1", _k("OPENROUTER_API_KEY", "openrouter"),
                           env("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free"), True,
                           "OpenRouter (:free models)"),
    "deepseek": Provider("deepseek", "https://api.deepseek.com", _k("DEEPSEEK_API_KEY", "deepseek"),
                         env("DEEPSEEK_MODEL", "deepseek-chat"), env_bool("DEEPSEEK_FREE", False),
                         "DeepSeek (paid)"),
    "omniroute": Provider("omniroute", env("OMNIROUTE_BASE_URL", "http://localhost:20128/v1"),
                          _k("OMNIROUTE_API_KEY", "omniroute"), env("OMNIROUTE_MODEL", "auto"),
                          env_bool("OMNIROUTE_FREE", False), "OmniRoute (your gateway)"),
}


def _order(name: str, default: str) -> list[str]:
    return [x.strip() for x in env(name, default).split(",") if x.strip()]


# Groq is the fastest; Gemini and DeepSeek are usually better at Telugu. Change the order in .env if you like.
ORDER_EN = _order("ORDER_EN", "groq,nvidia,gemini,openrouter,deepseek,omniroute")
ORDER_TE = _order("ORDER_TE", "gemini,groq,nvidia,openrouter,deepseek,omniroute")

USER_NAME = env("USER_NAME", "Boss")
DEFAULT_CITY = env("DEFAULT_CITY", "Hyderabad")
MAX_STEPS = env_int("MAX_STEPS", 6)
MAX_TOKENS = env_int("MAX_TOKENS", 700)
HISTORY_TURNS = env_int("HISTORY_TURNS", 10)

# Voice
TTS_ENABLED = env_bool("TTS_ENABLED", True)
TTS_VOICE_EN = env("TTS_VOICE_EN", "en-IN-PrabhatNeural")
TTS_VOICE_TE = env("TTS_VOICE_TE", "te-IN-MohanNeural")
TTS_RATE = env("TTS_RATE", "+8%")
STT_MODEL = env("STT_MODEL", "whisper-large-v3-turbo")
STT_LANGUAGE = env("STT_LANGUAGE", "")  # empty = auto-detect (English/Telugu). Set "te" or "en" to force.
HOTKEY_MIC = env("HOTKEY_MIC", "<ctrl>+<alt>+space")
HOTKEY_SHOW = env("HOTKEY_SHOW", "<ctrl>+<alt>+j")

# Screen understanding (needs a vision-capable model)
VISION_PROVIDER = env("VISION_PROVIDER", "nvidia")
VISION_MODEL = env("VISION_MODEL", "meta/llama-3.2-90b-vision-instruct")

REDUCE_MOTION = env_bool("REDUCE_MOTION", False)
AUTO_APPROVE_LEVEL = env_int("AUTO_APPROVE_LEVEL", 2)   # actions above this level (L3, L4) always ask; L0-L2 run without a dialog
def _pref_name() -> str:
    try:
        import json
        return json.loads((DATA_DIR / "prefs.json").read_text(encoding="utf-8")).get("assistant_name", "")
    except Exception:
        return ""


ASSISTANT_NAME = env("ASSISTANT_NAME") or _pref_name() or "JARVIS"
WAKE_WORD = (env("WAKE_WORD") or ASSISTANT_NAME).lower()
UPDATE_CHECK = env_bool("UPDATE_CHECK", True)
HANDS_FREE_ON_START = env_bool("HANDS_FREE_ON_START", False)
CLAP_ON_START = env_bool("CLAP_ON_START", False)


def github_repo() -> str:
    """'owner/name' of the GitHub repo this build came from (stamped into repo.txt by the release workflow)."""
    r = env("GITHUB_REPO")
    if r:
        return r
    for base in (Path(getattr(sys, "_MEIPASS", ROOT)), ROOT):
        f = base / "jarvis" / "repo.txt"
        if f.exists():
            t = f.read_text(encoding="utf-8").strip()
            if t and not t.startswith("OWNER/"):
                return t
    return ""


EXTRA_ALLOWED_DIRS = [Path(p).expanduser() for p in env("JARVIS_EXTRA_DIRS").split(";") if p.strip()]


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        for p in PROVIDERS.values():
            if p.key and len(p.key) > 8:
                msg = msg.replace(p.key, "***")
        record.msg, record.args = msg, ()
        return True


def setup_logging() -> logging.Logger:
    log = logging.getLogger("jarvis")
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    h = logging.FileHandler(DATA_DIR / "jarvis.log", encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    h.addFilter(_RedactFilter())
    log.addHandler(h)
    return log
