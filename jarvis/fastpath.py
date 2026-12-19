"""Instant command router (English + Telugu). No network, no LLM: these run in a few milliseconds.

Anything this file does not recognise is handed to the LLM agent, which understands free-form speech.
"""
from __future__ import annotations

import re
import unicodedata
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable, Optional

_ZW = re.compile(r"[\u200b-\u200d\u2060\ufeff]")
_TELUGU = re.compile(r"[\u0c00-\u0c7f]")


def lang_of(text: str) -> str:
    return "te" if _TELUGU.search(text or "") else "en"


@dataclass
class Fast:
    tool: str
    args: dict = field(default_factory=dict)
    before: Optional[str] = None                      # spoken immediately, before the tool runs
    after: Optional[Callable[[dict], str]] = None     # spoken after the tool succeeds (gets the result)
    lang: str = "en"


def norm(text: str) -> str:
    t = unicodedata.normalize("NFC", _ZW.sub("", text or "")).lower().strip()
    t = re.sub(r"[.,!?।\"']+$", "", t).strip()
    t = re.sub(r"^(hey |hi |ok |okay )?(jarvis|జార్విస్|జార్వీస్|జార్విస్)[,:]?\s*", "", t)
    for _ in range(3):
        t = re.sub(r"^(please|can you|could you|would you|will you|just|kindly)\s+", "", t)
    t = re.sub(r"\s+(please|now|for me)$", "", t)
    return t.strip()


def R(lang: str, en: str, te: str) -> str:
    return te if lang == "te" else en


SITES = {
    "youtube": "https://www.youtube.com", "google": "https://www.google.com", "gmail": "https://mail.google.com",
    "github": "https://github.com", "facebook": "https://www.facebook.com", "instagram": "https://www.instagram.com",
    "twitter": "https://x.com", "x": "https://x.com", "linkedin": "https://www.linkedin.com",
    "maps": "https://maps.google.com", "google maps": "https://maps.google.com", "netflix": "https://www.netflix.com",
    "amazon": "https://www.amazon.in", "flipkart": "https://www.flipkart.com", "wikipedia": "https://www.wikipedia.org",
    "stackoverflow": "https://stackoverflow.com", "drive": "https://drive.google.com",
    "google drive": "https://drive.google.com", "chatgpt": "https://chatgpt.com",
}

# Telugu-script spellings (and common variants) -> English names. Keys have spaces removed.
TE_ALIASES = {
    "యూట్యూబ్": "youtube", "గూగుల్": "google", "క్రోమ్": "chrome", "గూగుల్క్రోమ్": "chrome", "ఎడ్జ్": "edge",
    "నోట్ప్యాడ్": "notepad", "నోట్‌ప్యాడ్": "notepad", "కాలిక్యులేటర్": "calculator", "కేల్కులేటర్": "calculator",
    "వాట్సాప్": "whatsapp", "ఫేస్బుక్": "facebook", "ఇన్స్టాగ్రామ్": "instagram", "టెలిగ్రామ్": "telegram",
    "స్పాటిఫై": "spotify", "సెట్టింగ్స్": "settings", "సెట్టింగ్లు": "settings", "వీఎస్కోడ్": "vscode",
    "విఎస్కోడ్": "vscode", "ఫైల్ఎక్స్ప్లోరర్": "file explorer", "పెయింట్": "paint", "వర్డ్": "word",
    "ఎక్సెల్": "excel", "పవర్పాయింట్": "powerpoint", "కమాండ్ప్రాంప్ట్": "cmd", "టాస్క్మేనేజర్": "task manager",
    "జీమెయిల్": "gmail", "మ్యాప్స్": "maps", "కెమెరా": "camera", "నెట్ఫ్లిక్స్": "netflix", "గిట్హబ్": "github",
}

HOTKEYS = {
    "copy": "ctrl+c", "paste": "ctrl+v", "cut": "ctrl+x", "undo": "ctrl+z", "redo": "ctrl+y",
    "select all": "ctrl+a", "save": "ctrl+s", "save it": "ctrl+s", "new tab": "ctrl+t", "close tab": "ctrl+w",
    "reopen tab": "ctrl+shift+t", "next tab": "ctrl+tab", "refresh": "f5", "reload": "f5",
    "refresh the page": "f5", "maximize": "win+up", "maximise": "win+up", "minimize": "win+down",
    "minimise": "win+down", "switch window": "alt+tab", "switch windows": "alt+tab", "task view": "win+tab",
    "go back": "alt+left", "go forward": "alt+right", "full screen": "f11", "fullscreen": "f11",
    "zoom in": "ctrl+=", "zoom out": "ctrl+-", "enter": "enter", "press enter": "enter", "escape": "esc",
    "press escape": "esc", "find": "ctrl+f", "new window": "ctrl+n", "print": "ctrl+p",
}

UP_EN = r"(up|increase|raise|louder|higher|more|boost|max|full)"
DOWN_EN = r"(down|decrease|lower|reduce|quieter|softer|less|low)"
UP_TE = r"(పెంచు|పెంచండి|పెంచ|ఎక్కువ|పెంచి)"
DOWN_TE = r"(తగ్గించు|తగ్గించండి|తగ్గ|తక్కువ|తగ్గించి)"

OPEN_TE = (r"(?:ఓపెన్ చేయండి|ఓపెన్ చేయి|ఓపెన్ చెయ్యి|ఓపెన్ చెయ్|ఓపెన్ చేసి|తెరవండి|తెరువు|తెరవు|తెరిచి|ఓపెన్)")
CLOSE_TE = (r"(?:క్లోజ్ చేయండి|క్లోజ్ చేయి|క్లోజ్ చెయ్యి|క్లోజ్ చెయ్|మూసివేయండి|మూసివేయి|మూసేయి|మూసెయ్|క్లోజ్)")
SEARCH_TE = (r"(?:సెర్చ్ చేయండి|సెర్చ్ చేయి|సెర్చ్ చెయ్యి|వెతకండి|వెతుకు|వెతికి చూపించు|గూగుల్ చేయి)")


def _target(raw: str, lang: str) -> Fast | None:
    x = raw.strip()
    key = re.sub(r"\s+", "", x)
    if lang == "te":
        if key in TE_ALIASES:
            x = TE_ALIASES[key]
        elif _TELUGU.search(x):
            return None  # unknown Telugu-script app name: let the LLM work it out
    x = re.sub(r"^(the|my)\s+", "", x)
    x = re.sub(r"\s+(app|application|website|site|software)$", "", x)
    if not x:
        return None
    if x in SITES:
        url = SITES[x]
        return Fast("open_url", {"url": url}, R(lang, f"Opening {x}.", f"{x} తెరుస్తున్నాను."), lang=lang)
    if re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", x):
        return Fast("open_url", {"url": x}, R(lang, f"Opening {x}.", f"{x} తెరుస్తున్నాను."), lang=lang)
    if re.search(r"\b(folder|file|files|document)\b", x):
        return None
    return Fast("open_app", {"name": x}, R(lang, f"Opening {x}.", f"{x} తెరుస్తున్నాను."), lang=lang)


def match(text: str) -> Fast | None:  # noqa: C901 - a flat list of patterns reads best
    lang = lang_of(text)
    t = norm(text)
    if not t:
        return None

    # --- interrupt
    if re.fullmatch(r"(stop|cancel|quiet|shut up|enough|be quiet|stop talking|ఆపు|ఆపండి|చాలు|ఆగు)", t):
        return Fast("__stop__", lang=lang)

    # --- shutdown cancel / power (approval dialog still appears)
    if re.fullmatch(r"cancel (the )?(shutdown|restart)", t):
        return Fast("power", {"action": "cancel"}, R(lang, "Cancelling.", "రద్దు చేస్తున్నాను."), lang=lang)
    m = re.fullmatch(r"(shut ?down|restart|reboot)( the| my)?( laptop| pc| computer)?", t)
    if m:
        act = "restart" if m.group(1) in ("restart", "reboot") else "shutdown"
        return Fast("power", {"action": act}, lang=lang)

    # --- time and date
    if re.fullmatch(r"(what('s| is) )?(the )?(current )?time( is it)?( now| right now)?|what time is it( now)?|tell me the time", t) \
            or re.search(r"(టైమ్ ఎంత|సమయం ఎంత|ఇప్పుడు టైమ్|ఇప్పుడు సమయం)", t):
        return Fast("get_time", after=lambda r: R(lang, f"It's {r['time']}.", f"ఇప్పుడు సమయం {r['time']}."), lang=lang)
    if re.fullmatch(r"(what('s| is) )?(the |today'?s )?(date|day)( today)?( is it)?|what day is it( today)?", t) \
            or re.search(r"(తేదీ ఎంత|ఈ రోజు తేదీ|ఈరోజు తేదీ|ఈ రోజు ఏ రోజు)", t):
        return Fast("get_time", after=lambda r: R(lang, f"Today is {r['date']}.", f"ఈ రోజు {r['date']}."), lang=lang)

    # --- volume
    if re.search(r"\b(volume|sound)\b|వాల్యూమ్|శబ్దం|సౌండ్", t) or re.fullmatch(r"(louder|quieter|mute|unmute|turn it up|turn it down)", t) \
            or re.search(r"మ్యూట్", t):
        if re.search(r"unmute", t):
            return Fast("volume", {"action": "unmute"}, after=lambda r: R(lang, "Unmuted.", "అన్‌మ్యూట్ చేశాను."), lang=lang)
        if re.search(r"mute|మ్యూట్", t):
            return Fast("volume", {"action": "mute"}, after=lambda r: R(lang, "Muted.", "మ్యూట్ చేశాను."), lang=lang)
        n = re.search(r"(\d{1,3})", t)
        if n:
            lv = int(n.group(1))
            return Fast("volume", {"action": "set", "level": lv},
                        after=lambda r: R(lang, f"Volume set to about {lv} percent.", f"వాల్యూమ్ సుమారు {lv} శాతానికి సెట్ చేశాను."), lang=lang)
        if re.search(UP_EN + r"|turn it up", t) or re.search(UP_TE, t):
            return Fast("volume", {"action": "up", "level": 12}, after=lambda r: R(lang, "Volume up.", "వాల్యూమ్ పెంచాను."), lang=lang)
        if re.search(DOWN_EN + r"|turn it down", t) or re.search(DOWN_TE, t):
            return Fast("volume", {"action": "down", "level": 12}, after=lambda r: R(lang, "Volume down.", "వాల్యూమ్ తగ్గించాను."), lang=lang)

    # --- brightness
    if re.search(r"brightness|బ్రైట్", t):
        n = re.search(r"(\d{1,3})", t)
        if n:
            lv = int(n.group(1))
            return Fast("brightness", {"action": "set", "level": lv},
                        after=lambda r: R(lang, f"Brightness is now {r['now']} percent.", f"బ్రైట్‌నెస్ ఇప్పుడు {r['now']} శాతం."), lang=lang)
        if re.search(UP_EN, t) or re.search(UP_TE, t):
            return Fast("brightness", {"action": "up", "level": 15},
                        after=lambda r: R(lang, f"Brightness {r['now']} percent.", f"బ్రైట్‌నెస్ {r['now']} శాతం."), lang=lang)
        if re.search(DOWN_EN, t) or re.search(DOWN_TE, t):
            return Fast("brightness", {"action": "down", "level": 15},
                        after=lambda r: R(lang, f"Brightness {r['now']} percent.", f"బ్రైట్‌నెస్ {r['now']} శాతం."), lang=lang)

    # --- screenshot, lock, media
    if re.search(r"screen ?shot|capture (the |my )?screen|స్క్రీన్\s*షాట్", t) and not re.search(r"\b(what|describe|read|explain)\b", t):
        return Fast("screenshot", after=lambda r: R(lang, "Screenshot saved in Pictures, JarvisScreenshots.", "స్క్రీన్‌షాట్ తీశాను."), lang=lang)
    if re.fullmatch(r"lock( the| my)?( screen| laptop| pc| computer)?", t) or re.search(r"లాక్ చేయి|లాక్ చెయ్యి", t):
        return Fast("lock_screen", before=R(lang, "Locking.", "లాక్ చేస్తున్నాను."), lang=lang)
    if re.fullmatch(r"(pause|resume|play|play music|pause music|play pause|pause the music|pause the video|stop the music|stop music)", t) \
            or re.search(r"పాజ్|ప్లే చేయి", t):
        act = "stop" if t.startswith("stop") else "play_pause"
        return Fast("media", {"action": act}, after=lambda r: R(lang, "Done.", "సరే."), lang=lang)
    if re.fullmatch(r"(next|skip)( song| track)?|next song|తరువాతి పాట|నెక్స్ట్ సాంగ్", t):
        return Fast("media", {"action": "next"}, after=lambda r: R(lang, "Next.", "తరువాతిది."), lang=lang)
    if re.fullmatch(r"(previous|prev|last|go back to the previous)( song| track)", t) or re.search(r"ముందు పాట|ప్రివియస్", t):
        return Fast("media", {"action": "previous"}, after=lambda r: R(lang, "Previous.", "ముందుది."), lang=lang)

    # --- scrolling
    m = re.fullmatch(r"scroll (up|down)( a lot| more)?", t)
    if m:
        amt = (600 if m.group(1) == "up" else -600) * (2 if m.group(2) else 1)
        return Fast("scroll", {"amount": amt}, lang=lang)

    # --- weather (English)
    m = re.fullmatch(r"(what('s| is) )?(the )?weather( like)?( today| now)?( in ([\w ]+))?", t)
    if m:
        city = (m.group(7) or "").strip()
        return Fast("get_weather", {"city": city}, after=lambda r: R(
            lang, f"{r['city']}: {r['temperature_c']} degrees, humidity {r['humidity_pct']} percent, wind {r['wind_kmh']} kilometres per hour.",
            f"{r['city']}: {r['temperature_c']} డిగ్రీలు, తేమ {r['humidity_pct']} శాతం."), lang=lang)

    # --- youtube / search
    m = re.fullmatch(r"(?:play|search|find|watch)\s+(.+?)\s+on\s+youtube", t)
    if m:
        q = m.group(1)
        return Fast("open_url", {"url": "https://www.youtube.com/results?search_query=" + urllib.parse.quote(q)},
                    R(lang, f"Searching YouTube for {q}.", f"యూట్యూబ్‌లో {q} వెతుకుతున్నాను."), lang=lang)
    m = re.fullmatch(r"(?:search(?: google)?(?: for)?|google|look up)\s+(.+)", t)
    if m and not re.search(r"\b(file|files|folder|document|documents|my computer|laptop|pc)\b", m.group(1)):
        q = m.group(1)
        return Fast("open_url", {"url": "https://www.google.com/search?q=" + urllib.parse.quote(q)},
                    R(lang, f"Searching for {q}.", f"{q} కోసం వెతుకుతున్నాను."), lang=lang)
    m = re.fullmatch(r"(.+?)\s*(?:గురించి\s*)?" + SEARCH_TE, t)
    if m:
        q = m.group(1).strip()
        return Fast("open_url", {"url": "https://www.google.com/search?q=" + urllib.parse.quote(q)},
                    f"{q} కోసం వెతుకుతున్నాను.", lang="te")

    # --- type text
    m = re.fullmatch(r"type\s+(.+)", text.strip(), re.I)
    if m:
        return Fast("type_text", {"text": m.group(1)}, lang=lang)
    m = re.fullmatch(r"(.+?)\s*(?:అని\s*)?టైప్ చేయి", text.strip())
    if m:
        return Fast("type_text", {"text": m.group(1)}, lang=lang)

    # --- open / close
    m = re.fullmatch(r"(?:open|launch|start|run|go to)\s+(.+)", t)
    if m:
        return _target(m.group(1), lang)
    m = re.fullmatch(r"(.+?)\s*" + OPEN_TE, t)
    if m:
        return _target(m.group(1), "te")
    m = re.fullmatch(r"(?:close|quit|exit|kill)\s+(?:the\s+)?(.+)", t)
    if m and not re.search(r"\b(tab|window)\b$", m.group(1)):
        x = re.sub(r"\s+(app|application)$", "", m.group(1))
        return Fast("close_app", {"name": x}, after=lambda r: R(lang, f"Closed {x}.", f"{x} మూసివేశాను."), lang=lang)
    m = re.fullmatch(r"(.+?)\s*" + CLOSE_TE, t)
    if m:
        key = re.sub(r"\s+", "", m.group(1))
        x = TE_ALIASES.get(key, m.group(1).strip())
        if _TELUGU.search(x):
            return None
        return Fast("close_app", {"name": x}, after=lambda r: f"{x} మూసివేశాను.", lang="te")

    # --- hotkeys
    k = HOTKEYS.get(t)
    if k:
        return Fast("press_keys", {"keys": k}, lang=lang)
    return None
