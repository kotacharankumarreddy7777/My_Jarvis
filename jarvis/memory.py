"""SQLite memory: conversation history, remembered facts, taught commands, action log."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, ts REAL, role TEXT, content TEXT);
CREATE TABLE IF NOT EXISTS facts(id INTEGER PRIMARY KEY, ts REAL, text TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS macros(trigger TEXT PRIMARY KEY, command TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, created REAL, text TEXT, due REAL, done INTEGER DEFAULT 0, notified INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS contacts(id INTEGER PRIMARY KEY, name TEXT, email TEXT, phone TEXT, aliases TEXT);
CREATE TABLE IF NOT EXISTS drafts(id INTEGER PRIMARY KEY, ts REAL, to_addr TEXT, subject TEXT, body TEXT, sent INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS trips(id INTEGER PRIMARY KEY, ts REAL, title TEXT, origin TEXT, dest TEXT, depart TEXT, back TEXT, state TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS missions(id INTEGER PRIMARY KEY, ts REAL, goal TEXT, status TEXT, plan TEXT, approved_sha TEXT, result TEXT);
CREATE TABLE IF NOT EXISTS mission_steps(id INTEGER PRIMARY KEY, mission_id INTEGER, idx INTEGER, agent TEXT, task TEXT, deps TEXT, status TEXT, result TEXT, started REAL, ended REAL);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, ts REAL, tool TEXT, level INTEGER, args TEXT, approval TEXT, ok INTEGER, summary TEXT);
CREATE TABLE IF NOT EXISTS actions(id INTEGER PRIMARY KEY, ts REAL, tool TEXT, args TEXT, ok INTEGER, summary TEXT);
CREATE TABLE IF NOT EXISTS schema_version(version INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY, ts REAL, tool TEXT, args TEXT, detail TEXT, level INTEGER, expires_at REAL, resolved INTEGER DEFAULT 0, result INTEGER);
CREATE TABLE IF NOT EXISTS plan_versions(id INTEGER PRIMARY KEY, mission_id INTEGER, version INTEGER, plan TEXT, sha TEXT, created REAL, approved INTEGER DEFAULT 0);
"""

# Versioned migrations: (version, sql). Applied in order; each runs once.
MIGRATIONS = [
    (1, "ALTER TABLE actions ADD COLUMN expires_at REAL"),
    (2, "ALTER TABLE actions ADD COLUMN resolved INTEGER DEFAULT 0"),
    (3, "ALTER TABLE missions ADD COLUMN version INTEGER DEFAULT 1"),
]


def _current_version(db) -> int:
    row = db.execute("SELECT version FROM schema_version ORDER BY version DESC LIMIT 1").fetchone()
    return row[0] if row else 0


def _set_version(db, version: int) -> None:
    db.execute("INSERT OR REPLACE INTO schema_version(version) VALUES(?)", (version,))


class Memory:
    def __init__(self, path: Path | None = None):
        self.path = path or (config.DATA_DIR / "jarvis.db")
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.migrate()
        self.db.commit()

    def migrate(self) -> None:
        """Apply pending schema migrations in order."""
        cur = _current_version(self.db)
        for version, sql in MIGRATIONS:
            if version <= cur:
                continue
            try:
                self.db.execute(sql)
            except sqlite3.OperationalError:
                # Column may already exist (e.g. from an older full-schema create); treat as applied.
                pass
            _set_version(self.db, version)
            cur = version

    def _exec(self, sql: str, params: tuple = ()):
        with self._lock:
            cur = self.db.execute(sql, params)
            self.db.commit()
            return cur

    def _query(self, sql: str, params: tuple = ()):
        with self._lock:
            return self.db.execute(sql, params).fetchall()

    # conversation
    def add_message(self, role: str, content: str) -> None:
        if content and content.strip():
            self._exec("INSERT INTO messages(ts,role,content) VALUES(?,?,?)", (time.time(), role, content))

    def recent(self, turns: int) -> list[dict]:
        rows = self._query("SELECT role, content FROM messages ORDER BY id DESC LIMIT ?", (turns * 2,))
        return [{"role": r, "content": c} for r, c in reversed(rows)]

    def clear_history(self) -> None:
        self._exec("DELETE FROM messages")

    # facts
    def add_fact(self, text: str) -> None:
        self._exec("INSERT OR IGNORE INTO facts(ts,text) VALUES(?,?)", (time.time(), text.strip()))

    def facts(self) -> list[str]:
        return [r[0] for r in self._query("SELECT text FROM facts ORDER BY id")]

    def forget_fact(self, needle: str) -> int:
        cur = self._exec("DELETE FROM facts WHERE lower(text) LIKE ?", (f"%{needle.lower()}%",))
        return cur.rowcount

    # taught commands
    def add_macro(self, trigger: str, command: str) -> None:
        self._exec("INSERT OR REPLACE INTO macros(trigger,command,ts) VALUES(?,?,?)",
                   (trigger.strip().lower(), command.strip(), time.time()))

    def macros(self) -> dict[str, str]:
        return {t: c for t, c in self._query("SELECT trigger, command FROM macros")}

    def delete_macro(self, trigger: str) -> int:
        return self._exec("DELETE FROM macros WHERE trigger=?", (trigger.strip().lower(),)).rowcount

    # audit
    def log_action(self, tool: str, args: dict, ok: bool, summary: str) -> None:
        safe = json.dumps(args, ensure_ascii=False)[:500]
        self._exec("INSERT INTO actions(ts,tool,args,ok,summary) VALUES(?,?,?,?,?)",
                   (time.time(), tool, safe, int(ok), summary[:300]))

    def recent_actions(self, n: int = 20) -> list[tuple]:
        return self._query("SELECT ts, tool, args, ok, summary FROM actions ORDER BY id DESC LIMIT ?", (n,))

    # tasks and reminders (a task with a due time is a reminder)
    def add_task(self, text: str, due: float | None = None) -> int:
        return self._exec("INSERT INTO tasks(created,text,due) VALUES(?,?,?)", (time.time(), text.strip(), due)).lastrowid

    def tasks(self, include_done: bool = False) -> list[dict]:
        sql = "SELECT id, text, due, done FROM tasks" + ("" if include_done else " WHERE done=0") + " ORDER BY COALESCE(due, 9e18), id"
        return [{"id": i, "text": t, "due": d, "done": bool(x)} for i, t, d, x in self._query(sql)]

    def complete_task(self, needle: str) -> int:
        if needle.strip().isdigit():
            return self._exec("UPDATE tasks SET done=1 WHERE id=?", (int(needle),)).rowcount
        return self._exec("UPDATE tasks SET done=1 WHERE done=0 AND lower(text) LIKE ?", (f"%{needle.lower()}%",)).rowcount

    def due_tasks(self, now: float) -> list[dict]:
        rows = self._query("SELECT id, text FROM tasks WHERE done=0 AND notified=0 AND due IS NOT NULL AND due<=?", (now,))
        return [{"id": i, "text": t} for i, t in rows]

    def mark_notified(self, task_id: int) -> None:
        self._exec("UPDATE tasks SET notified=1 WHERE id=?", (task_id,))

    def audit(self, tool: str, level: int, args: str, approval: str, ok: bool, summary: str) -> None:
        self._exec("INSERT INTO audit(ts,tool,level,args,approval,ok,summary) VALUES(?,?,?,?,?,?,?)",
                   (time.time(), tool, level, args[:600], approval, int(ok), summary[:300]))

    def recent_audit(self, n: int = 50) -> list[tuple]:
        return self._query("SELECT ts, tool, level, approval, ok, summary FROM audit ORDER BY id DESC LIMIT ?", (n,))
