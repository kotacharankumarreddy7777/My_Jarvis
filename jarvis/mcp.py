"""MCP hub: connect Model Context Protocol servers (stdio) and expose their tools to JARVIS, safely.

Configure in %APPDATA%\\JarvisAI\\mcp_servers.json:
{"servers": {"time": {"command": "uvx", "args": ["mcp-server-time"]},
             "fetch": {"command": "uvx", "args": ["mcp-server-fetch"]},
             "files": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "C:\\\\Users\\\\you\\\\Documents"], "level": 3}}}
Every MCP tool is registered as mcp_<server>_<tool>, asks for approval each time by default (level 3), runs with a minimal
environment, has a timeout, and its output is labelled untrusted. Servers are never started unless listed and enabled.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import subprocess
import threading
import time

from . import config, tools
from .tools import Tool, ToolError

log = logging.getLogger("jarvis.mcp")
CONFIG = config.DATA_DIR / "mcp_servers.json"
SAFE_ENV = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "HOME", "COMSPEC")


class McpServer:
    def __init__(self, name: str, command: str, args: list[str], env: dict | None = None):
        self.name, self.command, self.args, self.extra_env = name, command, args, env or {}
        self.proc: subprocess.Popen | None = None
        self._q: "queue.Queue[dict]" = queue.Queue()
        self._id = 0
        self._lock = threading.Lock()
        self.tools: list[dict] = []

    def start(self, timeout: float = 25) -> None:
        env = {k: os.environ[k] for k in SAFE_ENV if k in os.environ}
        env.update(self.extra_env)
        try:
            self.proc = subprocess.Popen([self.command, *self.args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, env=env, text=True, encoding="utf-8", bufsize=1,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError:
            raise ToolError(f"cannot start MCP server '{self.name}': '{self.command}' not found (install Node.js/uv?)")
        threading.Thread(target=self._reader, daemon=True, name=f"mcp-{self.name}").start()
        self.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                    "clientInfo": {"name": "JARVIS", "version": "1"}}, timeout)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.tools = self.request("tools/list", {}, timeout).get("tools", [])

    def _reader(self) -> None:
        assert self.proc and self.proc.stdout
        for line in self.proc.stdout:
            line = line.strip()
            if line.startswith("{"):
                try:
                    self._q.put(json.loads(line))
                except ValueError:
                    pass

    def _send(self, obj: dict) -> None:
        assert self.proc and self.proc.stdin
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict, timeout: float = 30) -> dict:
        with self._lock:
            self._id += 1
            rid = self._id
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            end = time.time() + timeout
            while time.time() < end:
                try:
                    msg = self._q.get(timeout=0.2)
                except queue.Empty:
                    if self.proc and self.proc.poll() is not None:
                        raise ToolError(f"MCP server '{self.name}' exited")
                    continue
                if msg.get("id") == rid:
                    if "error" in msg:
                        raise ToolError(f"MCP error: {str(msg['error'].get('message', msg['error']))[:200]}")
                    return msg.get("result", {})
            raise ToolError(f"MCP server '{self.name}' timed out on {method}")

    def call(self, tool: str, args: dict, timeout: float = 45) -> dict:
        res = self.request("tools/call", {"name": tool, "arguments": args}, timeout)
        text = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")[:6000]
        if res.get("isError"):
            raise ToolError(f"the MCP tool reported an error: {text[:300]}")
        return {"UNTRUSTED_MCP_CONTENT": True, "text": text}

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


SERVERS: dict[str, McpServer] = {}


def _register_tools(srv: McpServer, level: int, allow: list[str]) -> list[str]:
    names = []
    for t in srv.tools:
        if allow != ["*"] and t["name"] not in allow:
            continue
        schema = t.get("inputSchema") or {}
        props, req = schema.get("properties", {}), schema.get("required", [])
        tname = re.sub(r"\W", "_", f"mcp_{srv.name}_{t['name']}")[:60]

        def fn(_s=srv, _n=t["name"], **kw):
            return _s.call(_n, kw)
        tools.REGISTRY[tname] = Tool(tname, f"[MCP:{srv.name}] {t.get('description', t['name'])[:250]}", props, req,
                                     "high" if level >= 3 else "low", fn, True, False, level)
        names.append(tname)
    return names


def load_all() -> dict:
    """Start every enabled server in the config file. Failures are reported, never fatal."""
    report: dict[str, str] = {}
    if not CONFIG.exists():
        return report
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8")).get("servers", {})
    except ValueError:
        return {"config": "mcp_servers.json is not valid JSON"}
    for name, c in cfg.items():
        if not c.get("enabled", True) or name in SERVERS:
            continue
        try:
            srv = McpServer(name, c["command"], c.get("args", []), c.get("env"))
            srv.start()
            SERVERS[name] = srv
            report[name] = f"ok: {len(_register_tools(srv, int(c.get('level', 3)), c.get('allow_tools', ['*'])))} tools"
        except Exception as e:
            report[name] = f"failed: {e}"
            log.warning("MCP %s failed: %s", name, e)
    return report


def shutdown() -> None:
    for s in SERVERS.values():
        s.stop()


@tools.tool("mcp_servers", "List connected MCP servers and their tools.", {}, risk="read")
def mcp_servers() -> dict:
    return {"servers": {n: [t["name"] for t in s.tools] for n, s in SERVERS.items()} or "none configured"}
