"""Developer workspace tools: Git (read-only by default), code search, project tree, running tests.
Commands never go through a shell. Anything that changes history or runs project code asks first. Repository scripts are never executed automatically."""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import time
from pathlib import Path

from . import tools
from .tools import ToolError, tool

TEST_COMMANDS = {("pytest",), ("python", "-m", "pytest"), ("python", "-m", "unittest"), ("npm", "test"), ("npm", "run", "test"),
                 ("dotnet", "test"), ("mvn", "test"), ("gradle", "test"), ("cargo", "test"), ("go", "test")}
SKIP = {"node_modules", ".git", "__pycache__", ".venv", "venv", "dist", "build", "bin", "obj", ".idea", ".vs"}


def _git(path: str, *args: str, timeout: int = 20) -> str:
    repo = tools.safe_path(path)
    if not repo.is_dir():
        raise ToolError("not a folder")
    try:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise ToolError("git is not installed or not on PATH")
    except subprocess.TimeoutExpired:
        raise ToolError("git timed out")
    if r.returncode != 0:
        raise ToolError((r.stderr or r.stdout).strip()[:300] or "git failed")
    return r.stdout


@tool("git_status", "Show the Git branch and changed files of a project folder.", {"path": {"type": "string"}}, risk="read")
def git_status(path: str) -> dict:
    return {"status": _git(path, "status", "--short", "--branch")[:3000]}


@tool("git_diff", "Show uncommitted changes (diff) of a project folder.",
      {"path": {"type": "string"}, "staged": {"type": "boolean"}}, ["path"], "read")
def git_diff(path: str, staged: bool = False) -> dict:
    out = _git(path, "diff", *(["--staged"] if staged else []), "--stat", "--patch", "--no-color")
    return {"UNTRUSTED_REPO_CONTENT": True, "diff": out[:7000], "truncated": len(out) > 7000}


@tool("git_log", "Show recent commits.", {"path": {"type": "string"}, "count": {"type": "integer"}}, ["path"], "read")
def git_log(path: str, count: int = 10) -> dict:
    return {"log": _git(path, "log", f"-{max(1, min(count, 30))}", "--pretty=format:%h %ad %an: %s", "--date=short")}


@tool("git_commit", "Stage all changes and commit them with the given message (git hooks are skipped). Asks the user first.",
      {"path": {"type": "string"}, "message": {"type": "string"}}, level=3)
def git_commit(path: str, message: str) -> dict:
    if not message.strip() or len(message) > 300:
        raise ToolError("commit message must be 1-300 characters")
    _git(path, "add", "-A")
    out = _git(path, "commit", "--no-verify", "-m", message)
    return {"committed": out.splitlines()[0] if out else "ok", "head": _git(path, "rev-parse", "--short", "HEAD").strip()}


@tool("git_push", "Push the current branch to its remote. Asks the user first.", {"path": {"type": "string"}}, level=4, risk="high")
def git_push(path: str) -> dict:
    return {"pushed": (_git(path, "push", timeout=60) or "done").strip()[:300]}


@tool("project_tree", "Show a folder's file tree (depth-limited).", {"path": {"type": "string"}, "depth": {"type": "integer"}}, ["path"], "read")
def project_tree(path: str, depth: int = 2) -> dict:
    root = tools.safe_path(path)
    lines, depth = [], max(1, min(depth, 4))

    def walk(d: Path, level: int):
        if len(lines) > 150:
            return
        for e in sorted(d.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
            if e.name in SKIP or e.name.startswith("."):
                continue
            lines.append("  " * level + e.name + ("/" if e.is_dir() else ""))
            if e.is_dir() and level + 1 < depth:
                walk(e, level + 1)
    walk(root, 0)
    return {"tree": "\n".join(lines)}


@tool("code_search", "Search for text or a regex inside a project's source files.",
      {"path": {"type": "string"}, "pattern": {"type": "string"}}, risk="read")
def code_search(path: str, pattern: str) -> dict:
    root = tools.safe_path(path)
    try:
        rx = re.compile(pattern, re.I)
    except re.error as e:
        raise ToolError(f"bad pattern: {e}")
    hits, end = [], time.time() + 5
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d not in SKIP and not d.startswith(".")]
        for f in fns:
            p = Path(dp) / f
            if p.suffix.lower() in {".png", ".jpg", ".exe", ".dll", ".zip", ".pdf", ".db", ".pyc"} or p.stat().st_size > 1_000_000:
                continue
            try:
                for n, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                    if rx.search(line):
                        hits.append(f"{p.relative_to(root)}:{n}: {line.strip()[:120]}")
                        if len(hits) >= 40:
                            return {"UNTRUSTED_REPO_CONTENT": True, "matches": hits, "truncated": True}
            except OSError:
                continue
        if time.time() > end:
            break
    return {"UNTRUSTED_REPO_CONTENT": True, "matches": hits}


@tool("run_tests", "Run a project's test command (pytest, python -m unittest, npm test, dotnet test, mvn test, gradle test, cargo test, go test) and report the result. Asks first because it runs project code.",
      {"path": {"type": "string"}, "command": {"type": "string", "description": "e.g. 'python -m unittest' or 'npm test'"}}, level=3)
def run_tests(path: str, command: str = "python -m unittest") -> dict:
    repo = tools.safe_path(path)
    argv = tuple(shlex.split(command, posix=False))
    if argv[:3] not in TEST_COMMANDS and argv[:2] not in TEST_COMMANDS and argv[:1] not in TEST_COMMANDS:
        raise ToolError("only standard test commands are allowed: pytest, python -m unittest, npm test, dotnet test, mvn test, gradle test, cargo test, go test")
    try:
        r = subprocess.run(list(argv), cwd=str(repo), capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise ToolError(f"'{argv[0]}' is not installed or not on PATH")
    except subprocess.TimeoutExpired:
        raise ToolError("tests took longer than 5 minutes and were stopped")
    tail = (r.stdout + "\n" + r.stderr).strip()[-2500:]
    return {"exit_code": r.returncode, "passed": r.returncode == 0, "output_tail": tail}
