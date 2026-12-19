"""Capability registry and application intelligence.

Typed capability metadata, Windows app discovery (Start Menu, registry, running
processes), alias/ambiguity resolution, browser-profile detection (without
touching secrets), launch verification and web fallback.

All discovery is read-only. No secret stores or password/cookie databases are
ever accessed.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import config
from .tools import REGISTRY, ToolError, tool, run_tool


IS_WIN = __import__("sys").platform.startswith("win")
HOME = Path.home()


# ---------------------------------------------------------------- capability metadata

@dataclass
class Capability:
    """Typed metadata for one executable capability."""
    id: str
    description: str
    schema: dict
    category: str
    permission: str
    risk: str
    level: int
    health: str = "unknown"        # ok | degraded | unknown | unavailable
    available: bool = True
    executor: str = ""             # tool name that executes it
    source: str = "builtin"        # builtin | discovered | registered
    tags: list[str] = field(default_factory=list)


class CapabilityRegistry:
    """Registry of executable capabilities, backed by tools.REGISTRY.

    Capabilities can be builtin (registered via @tool in modules) or discovered
    (apps, browsers, MCP servers, etc.). Every capability maps to a tool name.
    """

    def __init__(self) -> None:
        self._caps: dict[str, Capability] = {}
        self._lock = threading.Lock()
        self._import_builtin()

    def _import_builtin(self) -> None:
        """Register every tool already in tools.REGISTRY as a capability."""
        for name, t in REGISTRY.items():
            self.register(Capability(
                id=name,
                description=t.description,
                schema=t.schema()["function"]["parameters"],
                category=self._category(name),
                permission=t.risk,
                risk=t.risk,
                level=t.level,
                health="ok",
                available=True,
                executor=name,
                source="builtin",
                tags=self._tags(name),
            ))

    @staticmethod
    def _category(name: str) -> str:
        cats = {
            "open_app": "apps", "close_app": "apps", "list_windows": "windows",
            "focus_window": "windows", "minimize_all": "windows",
            "volume": "system", "brightness": "system", "media": "system",
            "lock_screen": "system", "power": "system", "kill_process": "system",
            "run_command": "system",
            "open_url": "web", "web_search": "web", "read_webpage": "web",
            "get_weather": "web",
            "type_text": "input", "press_keys": "input", "mouse_click": "input",
            "scroll": "input", "clipboard_get": "input", "clipboard_set": "input",
            "screenshot": "screen", "describe_screen": "screen", "ui_elements": "screen",
            "ui_click": "screen",
            "list_files": "files", "read_file": "files", "search_files": "files",
            "write_file": "files", "open_file": "files", "delete_file": "files",
            "make_document": "productivity", "read_document": "productivity",
            "zip_files": "productivity",
            "get_time": "system", "system_info": "system",
            "remember": "memory", "forget": "memory", "teach_command": "memory",
            "add_task": "memory", "remind_me": "memory", "list_tasks": "memory",
            "complete_task": "memory",
            "add_contact": "comms", "find_contact": "comms", "draft_email": "comms",
            "send_email": "comms", "compose_email": "comms", "read_inbox": "comms",
            "whatsapp_message": "comms",
            "plan_trip": "travel", "open_travel_site": "travel", "record_booking": "travel",
            "list_trips": "travel", "trip_itinerary": "travel",
            "create_mission": "missions", "run_mission": "missions", "mission_status": "missions",
            "list_missions": "missions", "pause_mission": "missions", "resume_mission": "missions",
            "cancel_mission": "missions", "edit_mission_step": "missions",
            "kb_add": "knowledge", "kb_search": "knowledge", "kb_sources": "knowledge",
            "kb_remove": "knowledge", "kb_add_url": "knowledge",
            "research_collect": "research",
            "git_status": "developer", "git_diff": "developer", "git_log": "developer",
            "git_commit": "developer", "git_push": "developer",
            "project_tree": "developer", "code_search": "developer", "run_tests": "developer",
            "find_free_api": "free_api", "call_free_api": "free_api",
            "delegate": "agents", "team_run": "agents", "agent_status": "agents",
            "mcp_servers": "mcp",
        }
        return cats.get(name, "general")

    @staticmethod
    def _tags(name: str) -> list[str]:
        return ["builtin"]

    def register(self, cap: Capability) -> None:
        with self._lock:
            self._caps[cap.id] = cap

    def get(self, cap_id: str) -> Capability | None:
        with self._lock:
            return self._caps.get(cap_id)

    def list(self, category: str | None = None) -> list[Capability]:
        with self._lock:
            caps = list(self._caps.values())
        if category:
            caps = [c for c in caps if c.category == category]
        return sorted(caps, key=lambda c: (c.category, c.id))

    def categories(self) -> list[str]:
        with self._lock:
            return sorted({c.category for c in self._caps.values()})


REGISTRY_CAPS = CapabilityRegistry()


# ---------------------------------------------------------------- Windows app discovery

_APP_DISCOVERY_CACHE: dict[str, Any] | None = None
_APP_DISCOVERY_LOCK = threading.Lock()


def _run(cmd: list[str], timeout: float = 5.0) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return (r.stdout or "") + (r.stderr or "")
    except Exception:
        return ""


def _start_menu_shortcuts() -> list[dict[str, str]]:
    """Discover apps from Start Menu .lnk shortcuts (read-only)."""
    apps: list[dict[str, str]] = []
    roots = [
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
        Path(os.environ.get("APPDATA", HOME)) / "Microsoft/Windows/Start Menu/Programs",
    ]
    seen: set[str] = set()
    for root in roots:
        if not root.exists():
            continue
        try:
            for f in root.rglob("*.lnk"):
                name = f.stem
                key = name.lower()
                if key in seen:
                    continue
                seen.add(key)
                apps.append({"id": key, "name": name, "path": str(f),
                             "source": "start_menu", "type": "shortcut"})
        except Exception:
            continue
    return apps


def _registry_uninstall() -> list[dict[str, str]]:
    """Discover apps from Windows registry uninstall entries (read-only, HKLM/HKCU)."""
    if not IS_WIN:
        return []
    import winreg
    apps: list[dict[str, str]] = []
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, path in roots:
        try:
            with winreg.OpenKey(hive, path) as key:
                for i in range(winreg.QueryInfoKey(key)[0]):
                    try:
                        sub = winreg.EnumKey(key, i)
                        with winreg.OpenKey(key, sub) as subkey:
                            try:
                                name = winreg.QueryValueEx(subkey, "DisplayName")[0]
                            except Exception:
                                continue
                            if not name:
                                continue
                            try:
                                icon = winreg.QueryValueEx(subkey, "DisplayIcon")[0]
                            except Exception:
                                icon = ""
                            try:
                                exe = winreg.QueryValueEx(subkey, "InstallLocation")[0]
                            except Exception:
                                exe = ""
                            key_id = re.sub(r"[^\w]+", "-", name.strip().lower()).strip("-")
                            apps.append({"id": key_id, "name": name, "path": exe or icon or "",
                                         "source": "registry", "type": "installed",
                                         "icon": icon})
                    except Exception:
                        continue
        except Exception:
            continue
    return apps


def _running_processes() -> list[dict[str, str]]:
    """List currently running processes as discovered apps (read-only)."""
    if not IS_WIN:
        return []
    try:
        import psutil
    except Exception:
        return []
    apps: list[dict[str, str]] = []
    seen: set[str] = set()
    try:
        for p in psutil.process_iter(["name", "exe"]):
            try:
                name = p.info.get("name") or ""
                exe = p.info.get("exe") or ""
                if not name:
                    continue
                key = re.sub(r"[^\w]+", "-", name.strip().lower()).strip("-")
                if key in seen:
                    continue
                seen.add(key)
                apps.append({"id": key, "name": name, "path": exe,
                             "source": "process", "type": "running"})
            except Exception:
                continue
    except Exception:
        pass
    return apps


def _browsers() -> list[dict[str, str]]:
    """Detect installed browsers and profiles without touching secrets."""
    if not IS_WIN:
        return []
    browsers: list[dict[str, str]] = []
    candidates = {
        "chrome": [r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
                   r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe",
                   r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe"],
        "edge": [r"%PROGRAMFILES(X86)%\Microsoft\Edge\Application\msedge.exe",
                 r"%PROGRAMFILES%\Microsoft\Edge\Application\msedge.exe"],
        "firefox": [r"%PROGRAMFILES%\Mozilla Firefox\firefox.exe",
                    r"%PROGRAMFILES(X86)%\Mozilla Firefox\firefox.exe"],
        "brave": [r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"],
        "opera": [r"%PROGRAMFILES%\Opera\opera.exe"],
    }
    profiles_base = {
        "chrome": "%LOCALAPPDATA%\\Google\\Chrome\\User Data",
        "edge": "%LOCALAPPDATA%\\Microsoft\\Edge\\User Data",
        "brave": "%LOCALAPPDATA%\\BraveSoftware\\Brave-Browser\\User Data",
        "firefox": "%APPDATA%\\Mozilla\\Firefox\\Profiles",
    }
    for bid, exes in candidates.items():
        exe_path = ""
        for e in exes:
            expanded = os.path.expandvars(e)
            if expanded and os.path.exists(expanded):
                exe_path = expanded
                break
        if not exe_path:
            continue
        profiles: list[str] = []
        base = os.path.expandvars(profiles_base.get(bid, ""))
        if base and os.path.isdir(base):
            try:
                for entry in os.listdir(base):
                    full = os.path.join(base, entry)
                    if os.path.isdir(full) and (entry == "Default" or entry.startswith("Profile ")):
                        profiles.append(entry)
            except Exception:
                pass
        browsers.append({"id": bid, "name": bid.title(), "path": exe_path,
                         "source": "browser", "type": "browser",
                         "profiles": profiles})
    return browsers


def discover_apps() -> dict[str, Any]:
    """Run all discovery sources and return a merged app catalog."""
    global _APP_DISCOVERY_CACHE
    with _APP_DISCOVERY_LOCK:
        if _APP_DISCOVERY_CACHE is not None:
            return _APP_DISCOVERY_CACHE
        start = time.time()
        catalog: dict[str, list[dict[str, str]]] = {
            "start_menu": _start_menu_shortcuts(),
            "registry": _registry_uninstall(),
            "processes": _running_processes(),
            "browsers": _browsers(),
        }
        merged: dict[str, dict[str, str]] = {}
        order = ["start_menu", "registry", "processes", "browsers"]
        for src in order:
            for app in catalog[src]:
                key = app["id"]
                if key not in merged:
                    merged[key] = app
                    merged[key]["discovery_sources"] = [src]
                else:
                    merged[key]["discovery_sources"].append(src)
        result = {
            "apps": list(merged.values()),
            "sources": {k: len(v) for k, v in catalog.items()},
            "duration_ms": round((time.time() - start) * 1000, 1),
        }
        _APP_DISCOVERY_CACHE = result
        return result


def refresh_app_discovery() -> dict[str, Any]:
    """Force re-discovery of apps."""
    global _APP_DISCOVERY_CACHE
    with _APP_DISCOVERY_LOCK:
        _APP_DISCOVERY_CACHE = None
    return discover_apps()


# ---------------------------------------------------------------- alias + ambiguity resolution

_ALIASES: dict[str, str] = {
    "chrome": "google chrome", "gc": "google chrome",
    "edge": "microsoft edge", "ie": "internet explorer",
    "word": "microsoft word", "excel": "microsoft excel",
    "powerpoint": "microsoft powerpoint", "ppt": "microsoft powerpoint",
    "vscode": "visual studio code", "vs code": "visual studio code",
    "cmd": "command prompt", "ps": "powershell",
    "explorer": "file explorer",
    "notepad": "notepad",
    "calculator": "calculator", "calc": "calculator",
    "spotify": "spotify",
    "slack": "slack",
    "discord": "discord",
    "zoom": "zoom",
    "teams": "microsoft teams",
    "outlook": "microsoft outlook",
    "telegram": "telegram",
    "whatsapp": "whatsapp",
    "steam": "steam",
}


def _match_score(query: str, name: str) -> int:
    q = query.lower().strip()
    n = name.lower().strip()
    if q == n:
        return 100
    if n.startswith(q):
        return 90
    if q in n:
        return 70
    if n in q:
        return 60
    # shared words
    qw = set(q.split())
    nw = set(n.split())
    if qw & nw:
        return 50
    return 0


def resolve_app(query: str, policy: str = "ask") -> dict[str, Any]:
    """Resolve an app name to one or more discovered candidates.

    policy:
      - "desktop_first": prefer installed desktop app; fall back to web search.
      - "web_first": open the official website.
      - "ask": return candidates and let the caller decide (no side effects).

    Works on all platforms: on non-Windows, discovery yields no apps, but alias
    resolution and web_fallback still function.
    """
    query = query.strip()
    if not query:
        return {"resolved": None, "candidates": [], "policy": policy, "error": "empty query"}

    catalog = discover_apps()
    apps = catalog["apps"]
    q_key = re.sub(r"[^\w]+", "-", query.lower()).strip("-")

    # exact alias match (OS-independent)
    alias_target = _ALIASES.get(q_key)
    if alias_target:
        query = alias_target

    # score all candidates (empty on non-Windows)
    scored = []
    for app in apps:
        score = _match_score(query, app["name"]) or _match_score(query, app["id"])
        if score > 0:
            scored.append((score, app))
    scored.sort(key=lambda x: -x[0])

    candidates = []
    for score, app in scored[:8]:
        candidates.append({
            "id": app["id"],
            "name": app["name"],
            "path": app.get("path", ""),
            "source": app["source"],
            "type": app["type"],
            "score": score,
            "profiles": app.get("profiles", []),
        })

    resolved = None
    if candidates:
        top = candidates[0]
        if top["score"] >= 90:
            resolved = top

    result: dict[str, Any] = {
        "resolved": resolved,
        "candidates": candidates,
        "policy": policy,
        "ambiguous": len([c for c in candidates if c["score"] >= 70]) > 1,
    }

    if policy == "web_first" and not resolved:
        result["web_fallback"] = f"https://www.google.com/search?q={urllib.parse.quote(query)}"
    elif policy == "desktop_first" and not resolved:
        result["web_fallback"] = f"https://www.google.com/search?q={urllib.parse.quote(query)}+download"

    return result


def launch_app(cap: dict[str, Any], profile: str | None = None,
               verify_timeout: float = 3.0) -> dict[str, Any]:
    """Launch a resolved app candidate and verify a window appeared.

    Never reads secrets. Browser profiles are passed as command-line args only.
    """
    if not IS_WIN:
        return {"ok": False, "error": "launch_app is Windows-only"}
    name = cap.get("name", "unknown")
    path = cap.get("path", "")
    source = cap.get("source", "")

    # browser with profile
    if cap.get("type") == "browser" and profile:
        profiles = cap.get("profiles", [])
        if profile not in profiles and profiles:
            return {"ok": False, "error": f"profile '{profile}' not found; available: {profiles}"}
        bid = cap["id"]
        profile_arg = f"--profile-directory={profile}" if profile != "Default" else ""
        cmd = f'start "" "{path}" {profile_arg}'.strip()
        try:
            subprocess.Popen(cmd, shell=True)
        except Exception as e:
            return {"ok": False, "error": f"failed to launch {name}: {e}"}
        hint = name
        verified = _wait_window(hint, verify_timeout)
        return {"ok": True, "launched": name, "method": f"browser({bid})",
                "profile": profile or "Default",
                "window_detected": verified}

    # shortcut / exe
    if source == "start_menu" and path:
        try:
            os.startfile(path)
        except Exception as e:
            return {"ok": False, "error": f"failed to open shortcut {name}: {e}"}
        hint = name
    elif source in ("registry", "process") and path and os.path.exists(path):
        try:
            subprocess.Popen(f'start "" "{path}"', shell=True)
        except Exception as e:
            return {"ok": False, "error": f"failed to launch {name}: {e}"}
        hint = name
    else:
        # known-app / web fallback
        url = cap.get("web_fallback")
        if url:
            webbrowser.open(url)
            return {"ok": True, "launched": name, "method": "web_fallback",
                    "url": url, "window_detected": False}
        return {"ok": False, "error": f"no launchable target for {name}"}

    verified = _wait_window(hint, verify_timeout)
    return {"ok": True, "launched": name, "method": source,
            "window_detected": verified}


def _wait_window(hint: str, timeout: float = 3.0) -> bool:
    if not hint:
        return True
    end = time.time() + timeout
    from .tools import _titles
    while time.time() < end:
        if any(hint.lower() in t.lower() for t in _titles()):
            return True
        time.sleep(0.1)
    return False


# ---------------------------------------------------------------- tools

@tool("list_capabilities", "List registered capabilities, optionally filtered by category.",
      {"category": {"type": "string", "description": "e.g. apps, web, files, system"}}, risk="read", level=0)
def list_capabilities(category: str = "") -> dict:
    caps = REGISTRY_CAPS.list(category or None)
    return {"capabilities": [
        {"id": c.id, "description": c.description, "category": c.category,
         "permission": c.permission, "level": c.level, "health": c.health,
         "available": c.available, "executor": c.executor, "source": c.source,
         "tags": c.tags}
        for c in caps
    ], "count": len(caps), "categories": REGISTRY_CAPS.categories()}


@tool("resolve_app", "Resolve an app name to discovered installation candidates. Returns matches "
      "and ambiguity; does not launch anything.",
      {"query": {"type": "string", "description": "app name to resolve"},
       "policy": {"type": "string", "description": "desktop_first | web_first | ask"}},
      ["query"], risk="read", level=0)
def resolve_app_tool(query: str, policy: str = "ask") -> dict:
    return resolve_app(query, policy)


@tool("launch_app", "Launch a resolved application or browser (with optional profile). Verifies a "
      "window appeared and falls back to the web when no desktop target exists.",
      {"query": {"type": "string", "description": "app name to launch"},
       "policy": {"type": "string", "description": "desktop_first | web_first | ask"},
       "profile": {"type": "string", "description": "browser profile name (e.g. Default, Profile 1)"}},
      ["query"], risk="low", level=1)
def launch_app_tool(query: str, policy: str = "desktop_first", profile: str | None = None) -> dict:
    resolution = resolve_app(query, policy)
    resolved = resolution.get("resolved")
    if not resolved:
        if resolution.get("web_fallback"):
            webbrowser.open(resolution["web_fallback"])
            return {"ok": True, "launched": query, "method": "web_fallback",
                    "url": resolution["web_fallback"], "ambiguous": resolution.get("ambiguous", False),
                    "candidates": resolution.get("candidates", [])}
        return {"ok": False, "error": f"could not resolve '{query}'",
                "candidates": resolution.get("candidates", []),
                "ambiguous": resolution.get("ambiguous", False)}
    return launch_app(resolved, profile)


@tool("discover_apps", "Scan Start Menu, registry uninstall entries, running processes and browsers "
      "to build the app catalog. Read-only; never touches secrets.",
      {}, risk="read", level=0)
def discover_apps_tool() -> dict:
    """Scan Start Menu, registry uninstall entries, running processes and browsers
    to build the app catalog. Read-only; never touches secrets."""
    return discover_apps()
@tool("refresh_app_discovery", "Force re-scan of installed applications and browsers.",
      {}, risk="read", level=0)
def refresh_app_discovery_tool() -> dict:
    return refresh_app_discovery()

