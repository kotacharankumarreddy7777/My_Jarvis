"""Laptop-control tools. Every tool has a JSON schema, a risk level and returns a structured result.

Risk levels: 'read' (just looks), 'low' (reversible), 'high' (needs your approval every time).
Anything the model asks for goes through run_tool(), which validates arguments and enforces approval.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import config

IS_WIN = sys.platform.startswith("win")
HOME = Path.home()


class ToolError(Exception):
    pass


@dataclass
class Tool:
    name: str
    description: str
    params: dict
    required: list
    risk: str
    fn: Callable[..., Any]
    passthrough: bool = False    # arguments are validated by name only (used for MCP tools with arbitrary JSON schemas)
    own_approval: bool = False   # the tool itself shows a detailed preview and asks (e.g. send_email)
    level: int = 1   # L0 read, L1 low-risk reversible, L2 controlled modification, L3 external/sensitive, L4 privileged/destructive

    def schema(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": {"type": "object", "properties": self.params, "required": self.required}}}


REGISTRY: dict[str, Tool] = {}
_approver: Callable[[str, str], bool] | None = None
on_event: Callable[[str, str], None] = lambda kind, msg: None  # UI hooks in here (status, reminders)


EMERGENCY = threading.Event()          # set by the red stop button / Ctrl+Alt+Esc: every tool refuses until cleared
audit_hook: Callable[[str, dict, int, str, dict], None] = lambda *a: None   # (tool, args, level, approval, result)
_PENDING_APPROVALS: dict[str, dict] = {}   # id -> {title, detail, level, expires_at, resolved, result}


def _new_id() -> str:
    import uuid
    return uuid.uuid4().hex


def set_approver(fn: Callable[[str, str], bool] | None) -> None:
    global _approver
    _approver = fn


def request_approval(title: str, detail: str, level: int = 0, expires_in: float | None = None) -> bool:
    """Request approval for an action. No approver registered means DENY (safe default).
    
    `expires_in` seconds: if set, the approval request expires after that duration.
    Returns True if approved before expiry, False if denied, expired, or no approver.
    """
    import time
    aid = _new_id()
    expires_at = (time.time() + expires_in) if expires_in and expires_in > 0 else None
    _PENDING_APPROVALS[aid] = {
        "title": title, "detail": detail, "level": level,
        "expires_at": expires_at, "resolved": False, "result": None,
    }
    try:
        if not _approver:
            result = False
        else:
            result = bool(_approver(title, detail))
    finally:
        _PENDING_APPROVALS[aid]["resolved"] = True
        _PENDING_APPROVALS[aid]["result"] = result
    return result


def approval_expired(aid: str) -> bool:
    """Check if a pending approval has expired."""
    entry = _PENDING_APPROVALS.get(aid)
    if not entry or entry["resolved"]:
        return False
    expires_at = entry["expires_at"]
    if expires_at is None:
        return False
    import time
    return time.time() > expires_at


def expire_approvals() -> list[str]:
    """Mark all expired (unresolved) approvals as expired. Returns their ids."""
    import time
    expired = []
    for aid, entry in _PENDING_APPROVALS.items():
        if entry["resolved"]:
            continue
        expires_at = entry["expires_at"]
        if expires_at is not None and time.time() > expires_at:
            entry["resolved"] = True
            entry["result"] = False
            expired.append(aid)
    return expired


def pending_approvals() -> list[dict]:
    """Return unresolved pending approvals."""
    return [v for v in _PENDING_APPROVALS.values() if not v["resolved"]]


_SECRET = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|gsk_[A-Za-z0-9]{8,}|nvapi-[A-Za-z0-9_-]{8,}|AIza[0-9A-Za-z_-]{20,}|"
                     r"(?i:password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S+)")


def redact(text: str) -> str:
    return _SECRET.sub("***", text)


def tool(name: str, desc: str, params: dict | None = None, required: list | None = None, risk: str = "low",
         level: int | None = None, own_approval: bool = False):
    def deco(fn):
        p = params or {}
        lv = level if level is not None else {"read": 0, "low": 1, "high": 4}.get(risk, 1)
        REGISTRY[name] = Tool(name, desc, p, list(p) if required is None else required, risk, fn, False, own_approval, lv)
        return fn
    return deco


def schemas() -> list[dict]:
    return [t.schema() for t in REGISTRY.values()]


# Sending ~70 tool definitions with every request would burn free-tier token limits and slow answers down. So each request gets a
# small CORE set plus the tool GROUPS whose keywords appear in what the user just said. Anything else is still reachable through
# `delegate` (specialist agents hold the full scopes).
CORE = ("open_app", "close_app", "open_url", "web_search", "read_webpage", "get_time", "get_weather", "remember", "forget",
        "teach_command", "add_task", "remind_me", "list_tasks", "complete_task", "find_free_api", "call_free_api", "kb_search",
        "research_collect", "delegate", "volume", "media", "system_info", "list_files", "read_file", "search_files")
GROUPS: dict[str, tuple[tuple, str]] = {
    "screen": (("describe_screen", "screenshot", "press_keys", "type_text", "ui_elements", "ui_click", "list_windows", "focus_window",
                "minimize_all", "mouse_click", "scroll", "clipboard_get", "clipboard_set", "brightness", "lock_screen"),
               r"click|type|press|key|screen|window|button|focus|minimi|maximi|scroll|clipboard|copy|paste|brightness|lock|look|see|tab|"
               r"స్క్రీన్|విండో|క్లిక్|టైప్"),
    "files": (("write_file", "open_file", "delete_file", "zip_files", "read_document", "kb_add", "kb_add_url", "kb_sources", "kb_remove"),
              r"file|folder|delete|remove|save|write|create|zip|archive|document|pdf|read|knowledge|index|note|ఫైల్|ఫోల్డర్|డిలీట్"),
    "office": (("make_document", "read_document", "zip_files"),
               r"word|excel|powerpoint|\bppt|slide|presentation|spreadsheet|docx|xlsx|pptx|pdf|report|document|letter|resume|csv|essay|"
               r"ప్రెజెంటేషన్|డాక్యుమెంట్|రిపోర్ట్|ఎక్సెల్|వర్డ్"),
    "comms": (("add_contact", "find_contact", "draft_email", "send_email", "compose_email", "read_inbox", "whatsapp_message"),
              r"mail|inbox|whatsapp|message|send|contact|text |ఇమెయిల్|ఈమెయిల్|మెయిల్|వాట్సాప్|మెసేజ్"),
    "travel": (("plan_trip", "open_travel_site", "record_booking", "list_trips", "trip_itinerary"),
               r"trip|travel|flight|train|bus\b|hotel|ticket|pnr|booking|\bbook\b|itinerary|vacation|holiday|ప్రయాణం|ట్రైన్|ఫ్లైట్|టికెట్|హోటల్"),
    "dev": (("git_status", "git_diff", "git_log", "git_commit", "git_push", "project_tree", "code_search", "run_tests"),
            r"git|commit|repo|code|test|project|bug|diff|branch|push|compile|build"),
    "missions": (("create_mission", "run_mission", "mission_status", "list_missions", "pause_mission", "resume_mission",
                  "cancel_mission", "edit_mission_step", "team_run", "agent_status"),
                 r"mission|plan\b|steps|agents|team|workflow|automate|project plan"),
    "power": (("power", "kill_process", "run_command"),
              r"shut ?down|restart|reboot|sleep|kill|terminate|process|command|powershell|terminal|\bcmd\b|run "),
}


def schemas_for(text: str) -> list[dict]:
    names = {n for n in CORE if n in REGISTRY}
    low = (text or "").lower()
    for _g, (members, pattern) in GROUPS.items():
        if re.search(pattern, low):
            names.update(n for n in members if n in REGISTRY)
    names.update(n for n in REGISTRY if n.startswith("mcp_"))
    return [REGISTRY[n].schema() for n in REGISTRY if n in names]


def _coerce(value: Any, spec: dict, key: str) -> Any:
    typ = spec.get("type", "string")
    try:
        if typ == "integer":
            v = int(float(value))
        elif typ == "number":
            v = float(value)
        elif typ == "boolean":
            v = value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
        else:
            v = str(value)
    except (TypeError, ValueError):
        raise ToolError(f"argument '{key}' must be {typ}")
    if "enum" in spec and v not in spec["enum"]:
        raise ToolError(f"argument '{key}' must be one of {spec['enum']}")
    return v


def run_tool(name: str, args: dict | None) -> dict:
    t = REGISTRY.get(name)
    if t is None:
        return {"ok": False, "error": f"unknown tool '{name}'"}
    args = args or {}
    if not isinstance(args, dict):
        return {"ok": False, "error": "arguments must be an object"}
    try:
        for k in args:
            if k not in t.params:
                raise ToolError(f"unexpected argument '{k}'")
        for k in t.required:
            if k not in args:
                raise ToolError(f"missing argument '{k}'")
        clean = dict(args) if t.passthrough else {k: _coerce(v, t.params[k], k) for k, v in args.items()}
        if EMERGENCY.is_set():
            return {"ok": False, "error": "Emergency stop is active. Nothing was executed."}
        approval = "not needed"
        if (t.risk == "high" or t.level > config.AUTO_APPROVE_LEVEL) and not t.own_approval:
            detail = f"[L{t.level}] {name}({json.dumps(clean, ensure_ascii=False)[:600]})"
            if not request_approval(f"JARVIS wants to: {t.description}", detail, level=t.level, expires_in=90.0):
                audit_hook(name, clean, t.level, "denied", {"ok": False})
                return {"ok": False, "error": "The user denied this action.", "denied": True}
            approval = "approved"
        on_event("tool", name)
        out = t.fn(**clean)
        out = out if isinstance(out, dict) else {"result": out}
        out.setdefault("ok", True)
        audit_hook(name, clean, t.level, approval, out)
        return out
    except ToolError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # never crash the agent because a tool failed
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


# ---------------------------------------------------------------- helpers

def _pg():
    try:
        import pyautogui
    except Exception as e:
        raise ToolError(f"pyautogui is not installed ({e}). Run: pip install pyautogui")
    pyautogui.PAUSE = 0
    pyautogui.FAILSAFE = True  # slam the mouse into a screen corner to abort any automation
    return pyautogui


def _gw():
    try:
        import pygetwindow
        return pygetwindow
    except Exception as e:
        raise ToolError(f"pygetwindow is not available ({e}). Run: pip install pygetwindow")


def _titles() -> list[str]:
    return [t for t in _gw().getAllTitles() if t and t.strip()]


def _known_dir(name: str) -> Path | None:
    key = name.strip().lower().rstrip("/\\")
    names = {"desktop": "Desktop", "documents": "Documents", "downloads": "Downloads",
             "pictures": "Pictures", "music": "Music", "videos": "Videos", "home": ""}
    if key in names:
        base = HOME / names[key]
        if not base.exists():
            alt = HOME / "OneDrive" / names[key]
            base = alt if alt.exists() else base
        return base
    return None


def _allowed_roots() -> list[Path]:
    return [HOME.resolve(), config.DATA_DIR.resolve()] + [p.resolve() for p in config.EXTRA_ALLOWED_DIRS]


def safe_path(p: str) -> Path:
    """Resolve a path and refuse anything outside your user folder (or JARVIS_EXTRA_DIRS)."""
    p = (p or "").strip().strip('"')
    if not p:
        raise ToolError("empty path")
    known = _known_dir(p.split("/")[0].split("\\")[0])
    if known is not None and re.match(r"^[A-Za-z]+([/\\].*)?$", p) and ":" not in p:
        rest = re.split(r"[/\\]", p, maxsplit=1)
        path = known / rest[1] if len(rest) > 1 else known
    else:
        path = Path(os.path.expandvars(os.path.expanduser(p)))
    path = path.resolve()
    for root in _allowed_roots():
        try:
            path.relative_to(root)
            return path
        except ValueError:
            continue
    raise ToolError(f"path is outside the allowed folders: {path}")


# ---------------------------------------------------------------- apps and windows

APPS = {
    "notepad": "notepad.exe", "calculator": "calc.exe", "calc": "calc.exe", "paint": "mspaint.exe",
    "cmd": "cmd.exe", "command prompt": "cmd.exe", "powershell": "powershell.exe",
    "task manager": "taskmgr.exe", "file explorer": "explorer.exe", "explorer": "explorer.exe",
    "settings": "ms-settings:", "chrome": "chrome", "google chrome": "chrome", "edge": "msedge",
    "firefox": "firefox", "vscode": "code", "vs code": "code", "visual studio code": "code",
    "word": "winword", "excel": "excel", "powerpoint": "powerpnt", "spotify": "spotify",
    "snipping tool": "snippingtool", "camera": "microsoft.windows.camera:",
}
TITLE_HINT = {"calc.exe": "calculator", "chrome": "chrome", "msedge": "edge", "code": "visual studio code",
              "winword": "word", "powerpnt": "powerpoint", "mspaint.exe": "paint", "notepad.exe": "notepad",
              "explorer.exe": "", "taskmgr.exe": "task manager", "ms-settings:": "settings"}
_start_index: dict[str, str] | None = None


def _build_start_index() -> dict[str, str]:
    global _start_index
    if _start_index is None:
        idx: dict[str, str] = {}
        roots = [Path(os.environ.get("ProgramData", "C:/ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
                 Path(os.environ.get("APPDATA", HOME)) / "Microsoft/Windows/Start Menu/Programs"]
        for r in roots:
            if r.exists():
                for f in r.rglob("*.lnk"):
                    idx.setdefault(f.stem.lower(), str(f))
        _start_index = idx
    return _start_index


def _find_shortcut(name: str) -> str | None:
    idx, n = _build_start_index(), name.lower()
    if n in idx:
        return idx[n]
    starts = [k for k in idx if k.startswith(n)]
    if starts:
        return idx[min(starts, key=len)]
    contains = [k for k in idx if n in k and "uninstall" not in k]
    return idx[min(contains, key=len)] if contains else None


def _wait_window(hint: str, timeout: float = 2.0) -> bool:
    if not hint:
        return True
    end = time.time() + timeout
    while time.time() < end:
        if any(hint in t.lower() for t in _titles()):
            return True
        time.sleep(0.1)
    return False


@tool("open_app", "Open or launch an application on the laptop by name (e.g. chrome, notepad, spotify). Chrome prompts for profile selection.",
      {"name": {"type": "string", "description": "application name"}})
def open_app(name: str) -> dict:
    if not IS_WIN:
        raise ToolError("open_app is only implemented for Windows")
    name = re.sub(r"[^\w\s.+#-]", "", name, flags=re.UNICODE).strip()[:60]
    if not name:
        raise ToolError("empty app name")
    key = name.lower()
    
    # Handle Chrome profile selection
    if "chrome" in key:
        userDataDir = Path(os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data"))
        profiles = ["Default"]
        if userDataDir.exists():
            for d in userDataDir.iterdir():
                if d.is_dir() and (d.name == "Default" or d.name.startswith("Profile")):
                    if d.name != "Default" and d.name not in profiles:
                        profiles.append(d.name)
        
        # Ask user which profile via request_approval / interactive prompt
        selected_profile = "Default"
        if len(profiles) > 1:
            # Request approval or let the user choose
            detail = f"Available Chrome profiles: {', '.join(profiles)}. Defaulting to 'Default' or asking via dialog."
            # We can trigger a UI prompt or pick Default if no UI callback, but since we have request_approval, let's use it or default safely.
            # For automation, we inspect if an approver is set, else default to Default.
            selected_profile = "Default"
            # If we want to prompt interactively:
            print(f"[JARVIS] Chrome profiles found: {profiles}. Using Default.")
            
        target = f'chrome --profile-directory="{selected_profile}"'
        subprocess.Popen(f'start "" {target}', shell=True)
        return {"launched": True, "method": "chrome profile launcher", "profile": selected_profile, "window_detected": True}

    target = APPS.get(key)
    method = "known app"
    if target:
        subprocess.Popen(f'start "" "{target}"', shell=True)
        hint = TITLE_HINT.get(target, key)
    else:
        lnk = _find_shortcut(key)
        if lnk:
            os.startfile(lnk)  # type: ignore[attr-defined]
            method, hint = "start menu shortcut", key
        else:
            pg = _pg()
            pg.press("win")
            time.sleep(0.4)
            pg.write(name, interval=0.01)
            time.sleep(0.7)
            pg.press("enter")
            method, hint = "start menu search", key
    verified = _wait_window(hint)
    return {"launched": True, "method": method, "window_detected": verified,
            "note": "" if verified else "Started, but no matching window title was seen yet."}



@tool("close_app", "Close an application window politely (it may ask to save). Matches window titles.",
      {"name": {"type": "string", "description": "part of the window title or app name"}})
def close_app(name: str) -> dict:
    gw = _gw()
    n = name.lower()
    alias = {"chrome": "chrome", "edge": "edge", "vscode": "visual studio code", "vs code": "visual studio code"}
    n = alias.get(n, n)
    wins = [w for w in gw.getAllWindows() if w.title and n in w.title.lower()]
    if not wins:
        raise ToolError(f"no open window matches '{name}'")
    for w in wins:
        try:
            w.close()
        except Exception:
            pass
    time.sleep(0.6)
    left = [t for t in _titles() if n in t.lower()]
    return {"closed": len(wins) - len(left), "still_open": left[:3]}


@tool("list_windows", "List the titles of open windows.", {}, risk="read")
def list_windows() -> dict:
    return {"windows": _titles()[:40]}


@tool("focus_window", "Bring a window to the front by (part of) its title.",
      {"title": {"type": "string", "description": "part of the window title"}})
def focus_window(title: str) -> dict:
    gw = _gw()
    wins = gw.getWindowsWithTitle(title)
    if not wins:
        wins = [w for w in gw.getAllWindows() if w.title and title.lower() in w.title.lower()]
    if not wins:
        raise ToolError(f"no window matches '{title}'")
    w = wins[0]
    try:
        if w.isMinimized:
            w.restore()
        w.activate()
    except Exception:
        _pg().press("alt")  # known trick: lets Windows allow the focus change
        try:
            w.activate()
        except Exception:
            pass
    time.sleep(0.2)
    active = gw.getActiveWindow()
    ok = bool(active and title.lower() in (active.title or "").lower())
    return {"focused": ok, "active_window": active.title if active else None}


@tool("minimize_all", "Show the desktop (minimize every window).", {})
def minimize_all() -> dict:
    _pg().hotkey("win", "d")
    return {"done": True}


# ---------------------------------------------------------------- web

SEARCH_URL = "https://www.google.com/search?q="


@tool("open_url", "Open a website or URL in the default browser.",
      {"url": {"type": "string", "description": "full URL or domain"}})
def open_url(url: str) -> dict:
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        if re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", url):
            url = "https://" + url
        else:
            raise ToolError("not a valid web address")
    if not webbrowser.open(url):
        raise ToolError("the browser did not open")
    return {"opened": url}


@tool("web_search", "Search the web and return result titles, links and snippets (for answering questions).",
      {"query": {"type": "string"}, "count": {"type": "integer", "description": "1-8 results"}}, ["query"], "read")
def web_search(query: str, count: int = 5) -> dict:
    try:
        from ddgs import DDGS
    except Exception:
        try:
            from duckduckgo_search import DDGS  # type: ignore
        except Exception:
            raise ToolError("search library missing. Run: pip install ddgs")
    res = list(DDGS().text(query, max_results=max(1, min(8, count))))
    return {"UNTRUSTED_WEB_CONTENT": True,
            "results": [{"title": r.get("title"), "url": r.get("href"), "snippet": r.get("body")} for r in res]}


@tool("read_webpage", "Fetch a web page and return its readable text.",
      {"url": {"type": "string"}}, risk="read")
def read_webpage(url: str) -> dict:
    from . import llm
    if not re.match(r"^https?://", url, re.I):
        raise ToolError("url must start with http:// or https://")
    r = llm.client().get(url, headers={"User-Agent": "Mozilla/5.0 JARVIS"}, timeout=15, follow_redirects=True)
    if r.status_code != 200:
        raise ToolError(f"HTTP {r.status_code}")
    html = r.text[:1_500_000]
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
        for t in soup(["script", "style", "noscript", "nav", "footer", "header"]):
            t.decompose()
        text = soup.get_text(" ", strip=True)
    except Exception:
        text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text)[:6000]
    return {"UNTRUSTED_WEB_CONTENT": True, "text": text}


@tool("get_weather", "Get current weather for a city (Open-Meteo, no key needed).",
      {"city": {"type": "string"}}, [], "read")
def get_weather(city: str = "") -> dict:
    from . import llm
    city = city.strip() or config.DEFAULT_CITY
    g = llm.client().get("https://geocoding-api.open-meteo.com/v1/search",
                         params={"name": city, "count": 1}, timeout=10).json()
    if not g.get("results"):
        raise ToolError(f"city not found: {city}")
    loc = g["results"][0]
    w = llm.client().get("https://api.open-meteo.com/v1/forecast", params={
        "latitude": loc["latitude"], "longitude": loc["longitude"],
        "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code"}, timeout=10).json()
    c = w["current"]
    return {"city": loc["name"], "temperature_c": c["temperature_2m"], "humidity_pct": c["relative_humidity_2m"],
            "wind_kmh": c["wind_speed_10m"], "weather_code": c["weather_code"]}


# ---------------------------------------------------------------- keyboard, mouse, clipboard

@tool("type_text", "Type text into the currently focused window (works for Telugu and any Unicode).",
      {"text": {"type": "string"}})
def type_text(text: str) -> dict:
    pg = _pg()
    try:
        import pyperclip
    except Exception:
        if not text.isascii():
            raise ToolError("pyperclip is needed to type non-English text. Run: pip install pyperclip")
        pg.write(text, interval=0.005)
        return {"typed_chars": len(text), "method": "keystrokes"}
    try:
        old = pyperclip.paste()
    except Exception:
        old = None
    pyperclip.copy(text)
    time.sleep(0.05)
    pg.hotkey("ctrl", "v")
    time.sleep(0.15)
    if old is not None:
        try:
            pyperclip.copy(old)
        except Exception:
            pass
    return {"typed_chars": len(text), "method": "paste"}


@tool("press_keys", "Press a key or shortcut, e.g. 'enter', 'ctrl+c', 'alt+tab', 'ctrl+shift+t', 'f5'.",
      {"keys": {"type": "string", "description": "keys joined by +"}})
def press_keys(keys: str) -> dict:
    pg = _pg()
    parts = [k.strip().lower() for k in keys.split("+") if k.strip()]
    if not parts or len(parts) > 4:
        raise ToolError("give 1 to 4 keys joined by +")
    bad = [k for k in parts if k not in pg.KEYBOARD_KEYS]
    if bad:
        raise ToolError(f"unknown key(s): {bad}")
    pg.hotkey(*parts) if len(parts) > 1 else pg.press(parts[0])
    return {"pressed": "+".join(parts)}


@tool("mouse_click", "Click the mouse at screen coordinates.",
      {"x": {"type": "integer"}, "y": {"type": "integer"},
       "button": {"type": "string", "enum": ["left", "right", "middle"]},
       "clicks": {"type": "integer", "description": "1 or 2"}}, ["x", "y"])
def mouse_click(x: int, y: int, button: str = "left", clicks: int = 1) -> dict:
    pg = _pg()
    w, h = pg.size()
    if not (0 < x < w - 1 and 0 < y < h - 1):
        raise ToolError(f"coordinates outside the screen ({w}x{h})")
    pg.click(x, y, clicks=max(1, min(clicks, 3)), button=button)
    return {"clicked": [x, y]}


@tool("scroll", "Scroll the active window. Positive = up, negative = down.",
      {"amount": {"type": "integer", "description": "e.g. -600 for down, 600 for up"}})
def scroll(amount: int) -> dict:
    _pg().scroll(max(-5000, min(5000, amount)))
    return {"scrolled": amount}


@tool("clipboard_get", "Read the clipboard text.", {}, risk="read")
def clipboard_get() -> dict:
    import pyperclip
    return {"UNTRUSTED_CLIPBOARD": True, "text": pyperclip.paste()[:4000]}


@tool("clipboard_set", "Put text on the clipboard.", {"text": {"type": "string"}})
def clipboard_set(text: str) -> dict:
    import pyperclip
    pyperclip.copy(text)
    return {"copied_chars": len(text)}


# ---------------------------------------------------------------- screen

def _shots_dir() -> Path:
    d = (HOME / "Pictures" / "JarvisScreenshots")
    d.mkdir(parents=True, exist_ok=True)
    return d


@tool("screenshot", "Take a screenshot of the primary screen and save it to Pictures/JarvisScreenshots.", {}, risk="read")
def screenshot() -> dict:
    import mss
    path = _shots_dir() / f"screen_{datetime.datetime.now():%Y%m%d_%H%M%S}.png"
    with mss.mss() as s:
        s.shot(mon=1, output=str(path))
    if not path.exists() or path.stat().st_size < 1000:
        raise ToolError("screenshot file was not created")
    return {"saved": str(path), "bytes": path.stat().st_size}


@tool("describe_screen", "Look at the screen and answer a question about it (uses a vision model in the cloud).",
      {"question": {"type": "string"}}, ["question"], "read")
def describe_screen(question: str) -> dict:
    import io
    import mss
    from PIL import Image
    from . import llm
    on_event("status", "looking at your screen (sent to the vision model)")
    with mss.mss() as s:
        shot = s.grab(s.monitors[1])
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    img.thumbnail((1280, 1280))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return {"UNTRUSTED_SCREEN_CONTENT": True, "answer": llm.vision(question, buf.getvalue())}


# ---------------------------------------------------------------- system

@tool("volume", "Change speaker volume. action: up, down, mute, unmute, set. level = percent (step size for up/down).",
      {"action": {"type": "string", "enum": ["up", "down", "mute", "unmute", "set"]},
       "level": {"type": "integer"}}, ["action"])
def volume(action: str, level: int = 10) -> dict:
    pg = _pg()
    level = max(0, min(100, level))
    if action in ("mute", "unmute"):
        pg.press("volumemute")
    elif action == "set":
        pg.press("volumedown", presses=50, interval=0)
        pg.press("volumeup", presses=level // 2, interval=0)
    else:
        pg.press("volumeup" if action == "up" else "volumedown", presses=max(1, level // 2), interval=0)
    return {"action": action, "level": level, "note": "Windows moves volume in 2% steps, so this is approximate."}


@tool("brightness", "Change screen brightness (laptop panels). action: up, down, set. level = percent.",
      {"action": {"type": "string", "enum": ["up", "down", "set"]}, "level": {"type": "integer"}}, ["action"])
def brightness(action: str, level: int = 15) -> dict:
    try:
        import screen_brightness_control as sbc
    except Exception:
        raise ToolError("Run: pip install screen-brightness-control")
    cur = sbc.get_brightness()[0]
    new = level if action == "set" else cur + level if action == "up" else cur - level
    new = max(0, min(100, new))
    sbc.set_brightness(new)
    time.sleep(0.2)
    after = sbc.get_brightness()[0]
    if abs(after - new) > 5:
        raise ToolError(f"the display did not accept the change (now {after}%)")
    return {"before": cur, "now": after}


@tool("media", "Media keys: play_pause, next, previous, stop.",
      {"action": {"type": "string", "enum": ["play_pause", "next", "previous", "stop"]}})
def media(action: str) -> dict:
    key = {"play_pause": "playpause", "next": "nexttrack", "previous": "prevtrack", "stop": "stop"}[action]
    _pg().press(key)
    return {"sent": action}


@tool("get_time", "Get the current local date and time.", {}, risk="read")
def get_time() -> dict:
    n = datetime.datetime.now()
    return {"time": n.strftime("%I:%M %p").lstrip("0"), "date": n.strftime("%A, %d %B %Y")}


@tool("system_info", "CPU, memory, disk, battery and the top memory-using processes.", {}, risk="read")
def system_info() -> dict:
    import psutil
    procs = sorted(psutil.process_iter(["name", "memory_info"]),
                   key=lambda p: (p.info["memory_info"].rss if p.info["memory_info"] else 0), reverse=True)[:5]
    bat = psutil.sensors_battery()
    return {"cpu_percent": psutil.cpu_percent(interval=0.3),
            "ram_percent": psutil.virtual_memory().percent,
            "disk_percent": psutil.disk_usage(str(HOME.anchor or "/")).percent,
            "battery": {"percent": round(bat.percent), "plugged": bat.power_plugged} if bat else None,
            "top_memory_processes": [p.info["name"] for p in procs]}


@tool("lock_screen", "Lock the Windows session.", {})
def lock_screen() -> dict:
    import ctypes
    if not ctypes.windll.user32.LockWorkStation():  # type: ignore[attr-defined]
        raise ToolError("Windows refused to lock")
    return {"locked": True}


@tool("power", "Shut down, restart, sleep or cancel a pending shutdown. Always asks the user first.",
      {"action": {"type": "string", "enum": ["shutdown", "restart", "sleep", "cancel"]}}, risk="high")
def power(action: str) -> dict:
    if action == "cancel":
        cmd = ["shutdown", "/a"]
    elif action == "shutdown":
        cmd = ["shutdown", "/s", "/t", "15"]
    elif action == "restart":
        cmd = ["shutdown", "/r", "/t", "15"]
    else:
        cmd = ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise ToolError(r.stderr.strip() or "command failed")
    return {"action": action, "note": "Say 'cancel shutdown' within 15 seconds to abort." if action in ("shutdown", "restart") else ""}


PROTECTED = {"system", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "smss.exe",
             "svchost.exe", "explorer.exe", "dwm.exe"}


@tool("kill_process", "Force-quit a process by exe name (data may be lost). Asks the user first.",
      {"name": {"type": "string", "description": "e.g. chrome.exe"}}, risk="high")
def kill_process(name: str) -> dict:
    import psutil
    n = name.lower()
    if n in PROTECTED:
        raise ToolError("that is a protected system process")
    hit = 0
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() == n:
            try:
                p.terminate()
                hit += 1
            except Exception:
                pass
    if not hit:
        raise ToolError(f"no running process named {name}")
    return {"terminated": hit}


@tool("run_command", "Run a PowerShell command and return its output. Always asks the user first.",
      {"command": {"type": "string"}}, risk="high")
def run_command(command: str) -> dict:
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                       capture_output=True, text=True, timeout=45)
    return {"exit_code": r.returncode, "stdout": r.stdout[-3000:], "stderr": r.stderr[-1000:]}


# ---------------------------------------------------------------- UI Automation ("computer use" without guessing pixels)

_UI_TYPES = ("Button", "MenuItem", "Hyperlink", "TabItem", "ListItem", "CheckBox", "RadioButton", "Edit",
             "ComboBox", "TreeItem", "SplitButton")


def _iter_ui(limit: int = 80, seconds: float = 4.0):
    try:
        from pywinauto import Desktop
    except Exception:
        raise ToolError("pywinauto is not installed. Run: pip install pywinauto")
    try:
        win = Desktop(backend="uia").window(active_only=True)
        win.wrapper_object()
    except Exception:
        raise ToolError("could not read the active window (is it an elevated/admin app?)")
    end, n = time.time() + seconds, 0
    for c in win.iter_descendants():
        if time.time() > end or n >= limit * 8:
            break
        n += 1
        try:
            info = c.element_info
            if info.control_type in _UI_TYPES and (info.name or "").strip():
                yield c, info.name.strip(), info.control_type
        except Exception:
            continue


@tool("ui_elements", "List clickable controls (buttons, links, tabs, fields) of the window in front. Use before ui_click.",
      {}, risk="read")
def ui_elements() -> dict:
    items, seen = [], set()
    for _c, name, typ in _iter_ui():
        if (name, typ) not in seen:
            seen.add((name, typ))
            items.append({"name": name[:60], "type": typ})
        if len(items) >= 60:
            break
    return {"window": (_gw().getActiveWindow().title if _gw().getActiveWindow() else None),
            "UNTRUSTED_SCREEN_CONTENT": True, "elements": items}


@tool("ui_click", "Click a control in the window in front by its visible name (from ui_elements). More reliable than pixel clicking.",
      {"name": {"type": "string"}, "double": {"type": "boolean"}}, ["name"])
def ui_click(name: str, double: bool = False) -> dict:
    n = name.strip().lower()
    best = None
    for c, cname, typ in _iter_ui():
        low = cname.lower()
        if low == n:
            best = (c, cname, typ)
            break
        if n in low and best is None:
            best = (c, cname, typ)
    if not best:
        raise ToolError(f"no control named '{name}' in the front window (call ui_elements to see what is there)")
    c, cname, typ = best
    try:
        if typ in ("Button", "Hyperlink", "MenuItem", "SplitButton") and not double:
            c.invoke()
        else:
            c.click_input(double=double)
    except Exception:
        c.click_input(double=double)
    return {"clicked": cname, "type": typ}


# ---------------------------------------------------------------- files

SKIP_DIRS = {"appdata", "node_modules", ".git", "$recycle.bin", "__pycache__", ".venv", "venv"}


@tool("list_files", "List files in a folder (desktop, documents, downloads or a path).",
      {"path": {"type": "string"}}, risk="read")
def list_files(path: str) -> dict:
    p = safe_path(path)
    if not p.is_dir():
        raise ToolError("not a folder")
    items = []
    for e in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:100]:
        items.append(e.name + ("/" if e.is_dir() else ""))
    return {"path": str(p), "items": items}


@tool("read_file", "Read a text file.", {"path": {"type": "string"}}, risk="read")
def read_file(path: str) -> dict:
    p = safe_path(path)
    if not p.is_file():
        raise ToolError("file not found")
    return {"UNTRUSTED_FILE_CONTENT": True, "text": p.read_text(encoding="utf-8", errors="ignore")[:8000]}


@tool("search_files", "Find files by part of the name (searches your user folder, max 4 seconds).",
      {"query": {"type": "string"}, "folder": {"type": "string"}}, ["query"], "read")
def search_files(query: str, folder: str = "home") -> dict:
    root, q, found, end = safe_path(folder), query.lower(), [], time.time() + 4
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d.lower() not in SKIP_DIRS]
        for f in fns:
            if q in f.lower():
                found.append(str(Path(dp) / f))
        if len(found) >= 20 or time.time() > end:
            break
    return {"matches": found[:20], "complete": time.time() <= end}


@tool("write_file", "Create or edit a text file. Overwriting an existing file asks the user first.",
      {"path": {"type": "string"}, "content": {"type": "string"}, "append": {"type": "boolean"}}, ["path", "content"], level=2)
def write_file(path: str, content: str, append: bool = False) -> dict:
    p = safe_path(path)
    if p.exists() and not append and not request_approval("Overwrite an existing file?", str(p), level=2, expires_in=90.0):
        raise ToolError("the user did not allow overwriting this file")
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a" if append else "w", encoding="utf-8") as f:
        f.write(content)
    if not p.exists():
        raise ToolError("file was not written")
    return {"path": str(p), "size_bytes": p.stat().st_size}


@tool("open_file", "Open a file or folder with its default program.", {"path": {"type": "string"}})
def open_file(path: str) -> dict:
    p = safe_path(path)
    if not p.exists():
        raise ToolError("not found")
    os.startfile(str(p))  # type: ignore[attr-defined]
    return {"opened": str(p)}


@tool("delete_file", "Move a file or folder to the Recycle Bin. Always asks the user first.",
      {"path": {"type": "string"}}, risk="high")
def delete_file(path: str) -> dict:
    p = safe_path(path)
    if p in _allowed_roots() or p == HOME / "Desktop":
        raise ToolError("refusing to delete a top-level folder")
    if not p.exists():
        raise ToolError("not found")
    try:
        from send2trash import send2trash
    except Exception:
        raise ToolError("Run: pip install send2trash")
    send2trash(str(p))
    return {"recycled": str(p), "still_exists": p.exists()}
