"""Workspace pages (Missions, Agents, Knowledge, Docs, Developer, Travel, Neural Center, System). All are thin, real front-ends:
every button calls an actual tool or manager in a background thread and shows the true result."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTextBrowser,
                               QVBoxLayout, QWidget)

from . import agents, config, hardware, llm, tools


def pretty(r) -> str:
    if isinstance(r, str):
        return r
    try:
        return json.dumps(r, ensure_ascii=False, indent=2, default=str)
    except Exception:
        return str(r)


def T(name: str, **map_) -> Callable[[dict], dict]:
    """Build an action that runs tool `name`; map_ maps tool-arg -> field key (or a literal if prefixed with '='). """
    def run(v: dict):
        args = {}
        for arg, key in map_.items():
            val = key[1:] if key.startswith("=") else v.get(key, "")
            if val != "":
                args[arg] = int(val) if arg in ("mission_id", "trip_id", "step", "count", "depth") and str(val).isdigit() else val
        return tools.run_tool(name, args)
    return run


class ActionPage(QWidget):
    done = Signal(str)

    def __init__(self, title: str, blurb: str, fields: list[tuple], actions: list[tuple], auto: Callable[[], str] | None = None,
                 interval_ms: int = 2000):
        super().__init__()
        self.edits: dict[str, QLineEdit] = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        h = QLabel(title.upper())
        h.setObjectName("h")
        lay.addWidget(h)
        b = QLabel(blurb)
        b.setObjectName("dim")
        b.setWordWrap(True)
        lay.addWidget(b)
        grid = QGridLayout()
        for r, f in enumerate(fields):
            key, label, hint = f[0], f[1], f[2]
            browse = f[3] if len(f) > 3 else ""
            e = QLineEdit()
            e.setPlaceholderText(hint)
            self.edits[key] = e
            grid.addWidget(QLabel(label), r, 0)
            grid.addWidget(e, r, 1)
            if browse:
                bb = QPushButton("Browse")
                bb.clicked.connect(lambda _=False, k=key, kind=browse: self._browse(k, kind))
                grid.addWidget(bb, r, 2)
        lay.addLayout(grid)
        row = QHBoxLayout()
        for label, fn in actions:
            btn = QPushButton(label)
            btn.clicked.connect(lambda _=False, f=fn: self._run(f))
            row.addWidget(btn)
        row.addStretch()
        lay.addLayout(row)
        self.out = QTextBrowser()
        self.out.setStyleSheet("QTextBrowser { font-family: Consolas, 'Segoe UI'; font-size: 12px; color: #cfeaf5; }")
        lay.addWidget(self.out, 1)
        self.done.connect(self.out.setPlainText)
        if auto:
            self._auto = auto
            self.timer = QTimer(self)
            self.timer.timeout.connect(self._tick)
            self.timer.start(interval_ms)

    def _tick(self) -> None:
        if self.isVisible():
            try:
                self.out.setPlainText(self._auto())
            except Exception as e:
                self.out.setPlainText(f"Error: {e}")

    def _browse(self, key: str, kind: str) -> None:
        p = QFileDialog.getExistingDirectory(self, "Choose folder") if kind == "dir" else QFileDialog.getOpenFileName(self, "Choose file")[0]
        if p:
            self.edits[key].setText(p)

    def values(self) -> dict:
        return {k: e.text().strip() for k, e in self.edits.items()}

    def _run(self, fn: Callable[[dict], object]) -> None:
        vals = self.values()
        self.out.setPlainText("Working…")

        def work():
            try:
                self.done.emit(pretty(fn(vals)))
            except Exception as e:
                self.done.emit(f"Error: {type(e).__name__}: {e}")
        threading.Thread(target=work, daemon=True).start()


def build_pages(ctl, memory) -> list[tuple[str, str, QWidget]]:
    """Returns [(icon+label, tooltip, widget)] in navigation order."""
    mgr = memory_missions(ctl)
    pages: list[tuple[str, str, QWidget]] = []

    def ask(template: str):
        def run(v: dict):
            ctl.submit(template.format(**{k: v.get(k, "") or "…" for k in ("topic", "path", "q", "a", "b", "c", "d")}))
            return "Sent to JARVIS. Watch the Home screen for progress and the result."
        return run

    pages.append(("◎ Missions", "Plan, approve and run multi-step missions", ActionPage(
        "Mission control",
        "Describe an outcome. JARVIS drafts a plan of steps for specialist agents; you review it; it only runs after you approve THAT plan. "
        "Missions survive a restart. Editing a step removes the approval.",
        [("goal", "Goal", "e.g. research the best laptops under 60000 and make a comparison spreadsheet"), ("id", "Mission #", "number from the list")],
        [("Draft plan", T("create_mission", goal="goal")), ("Run (asks you)", T("run_mission", mission_id="id")),
         ("Status", T("mission_status", mission_id="id")), ("Pause", T("pause_mission", mission_id="id")),
         ("Resume", T("resume_mission", mission_id="id")), ("Cancel", T("cancel_mission", mission_id="id")),
         ("List all", T("list_missions"))])))

    def agents_text() -> str:
        lines = [f"Hardware tier: {hardware.PROFILE.tier}  ({hardware.PROFILE.cpus} CPUs, {hardware.PROFILE.ram_gb} GB RAM)  "
                 f"-> up to {hardware.PROFILE.max_parallel_agents} agents in parallel\n"]
        for n, st in agents.STATUS.items():
            lines.append(f"{'● ' if st['state'] == 'running' else '○ '}{n:12s} runs={st['runs']:<3d} {st['state']:8s} {st['task'] if st['state'] == 'running' else st['last']}")
        lines.append("\nRecent activity:")
        for e in list(agents.FEED)[-18:][::-1]:
            lines.append(f"{time.strftime('%H:%M:%S', time.localtime(e['ts']))} {e['agent']:11s} {e['kind']:6s} {e['text'][:110]}")
        return "\n".join(lines)
    pages.append(("☰ Agents", "Specialist agents, scopes and live activity", ActionPage(
        "Agents", "Each agent can use only its own tools. Live view refreshes every 2 seconds.", [],
        [("Show scopes", lambda v: tools.run_tool("agent_status", {}))], auto=agents_text)))

    pages.append(("📚 Knowledge", "Your documents, searchable offline, with sources", ActionPage(
        "Knowledge base",
        "Add files or folders (txt, md, code, pdf, docx, pptx, xlsx, html). Search works offline, in English and Telugu, and always shows the source. "
        "This is keyword search, not AI training.",
        [("path", "File / folder", r"C:\Users\you\Documents\study", "dir"), ("query", "Search for", "words to find")],
        [("Add to knowledge", T("kb_add", path="path")), ("Search", T("kb_search", query="query")),
         ("List sources", T("kb_sources")), ("Remove source", T("kb_remove", source="path"))])))

    pages.append(("📄 Docs", "Create Word, Excel, PowerPoint, PDF files", ActionPage(
        "Productivity studio",
        "Tell JARVIS what you need; it writes a real file in Documents\\JARVIS, then re-opens it to verify. Overwriting asks first.",
        [("topic", "Topic / request", "e.g. quarterly sales report for my shop, 5 sections")],
        [("Word report", ask("Create a Word document (docx) about: {topic}. Use make_document and tell me the path.")),
         ("PowerPoint", ask("Create a PowerPoint (pptx) presentation about: {topic}, with speaker notes. Use make_document.")),
         ("Excel sheet", ask("Create an Excel (xlsx) spreadsheet for: {topic}, with formulas and a chart where useful. Use make_document.")),
         ("PDF", ask("Create a PDF about: {topic}. Use make_document.")),
         ("Open folder", lambda v: _open_docs())])))

    pages.append(("</> Developer", "Git, code search, project tree, tests", ActionPage(
        "Developer workspace",
        "Point at a project folder inside your user folder. Git reading is free; commit, push and running tests ask first. Repository scripts are never run automatically.",
        [("path", "Project folder", r"C:\Users\you\Projects\app", "dir"), ("q", "Search pattern", "text or regex"), ("cmd", "Test command", "python -m unittest")],
        [("Git status", T("git_status", path="path")), ("Diff", T("git_diff", path="path")), ("Log", T("git_log", path="path")),
         ("Tree", T("project_tree", path="path")), ("Search code", T("code_search", path="path", pattern="q")),
         ("Run tests", T("run_tests", path="path", command="cmd"))])))

    pages.append(("✈ Travel", "Plan trips, open official booking pages (cannot book)", ActionPage(
        "Travel planner",
        "JARVIS plans and opens official search/booking pages. It cannot book or pay: you finish on the site and may tell JARVIS the reference to save.",
        [("o", "From", "Hyderabad"), ("d", "To", "Goa"), ("date", "Date", "YYYY-MM-DD"), ("trip", "Trip #", "for the buttons on the right"), ("ref", "Booking ref", "PNR / id you received")],
        [("Plan trip", T("plan_trip", origin="o", destination="d", date="date")),
         ("Flights", T("open_travel_site", trip_id="trip", kind="=flights")), ("Trains", T("open_travel_site", trip_id="trip", kind="=trains")),
         ("Hotels", T("open_travel_site", trip_id="trip", kind="=hotels")), ("Maps", T("open_travel_site", trip_id="trip", kind="=maps")),
         ("Save my ref", T("record_booking", trip_id="trip", provider="=user-reported", reference="ref")),
         ("My trips", T("list_trips"))])))

    def neural_text() -> str:
        out = [f"FREE-ONLY MODE: {'OFF (paid providers allowed)' if config.ALLOW_PAID else 'ON (paid / unknown-cost blocked)'}",
               f"Hardware: {hardware.PROFILE.tier}   Approval policy: actions above level L{config.AUTO_APPROVE_LEVEL} always ask\n", "PROVIDERS"]
        for n, p in config.PROVIDERS.items():
            st = llm.stats.get(n)
            state = "no key" if not p.enabled else ("USABLE" if p.usable else f"BLOCKED ({p.blocked_reason})")
            last = f"last {st['seconds']}s {'ok' if st['ok'] else 'FAILED'}" if st else "not used yet"
            out.append(f"  {n:10s} {p.model:44s} {state:28s} {last}")
        out += ["", "WHAT 'TRAINING' MEANS HERE",
                "  Knowledge indexing  : your documents are chunked and made searchable (Knowledge page). Fast, private, reversible.",
                "  Memory              : facts you tell JARVIS and commands you teach it (SQLite). You can view and delete them.",
                "  Model training      : NOT done. Provider models are not changed; fine-tuning needs approved datasets, evaluation and a GPU service,",
                "                        and is not built into this version."]
        return "\n".join(out)
    pages.append(("🧠 Neural", "Providers, cost policy, latency, what is trained vs indexed", ActionPage(
        "Neural center", "Real provider status from this session.", [],
        [("Run latency benchmark", lambda v: __import__("jarvis.main", fromlist=["x"]).bench_text())], auto=neural_text, interval_ms=3000)))

    def audit_text(v):
        rows = memory.recent_audit(40)
        return "\n".join(f"{time.strftime('%d %b %H:%M:%S', time.localtime(t))}  L{lv}  {tool:22s} {ap:11s} {'ok' if ok else 'FAIL'}  {sm[:70]}"
                         for t, tool, lv, ap, ok, sm in rows) or "No actions yet."
    pages.append(("🖥 System", "System info, windows, audit trail, emergency stop", ActionPage(
        "System and safety",
        "Every action JARVIS takes is logged here with its permission level and whether you approved it (secrets are masked).",
        [],
        [("System info", T("system_info")), ("Open windows", T("list_windows")), ("Audit trail", audit_text),
         ("EMERGENCY STOP", lambda v: (ctl.emergency(), "Emergency stop activated. Give a new command to resume.")[1])])))
    return pages


def memory_missions(ctl):
    return getattr(ctl.agent, "missions", None)


def _open_docs() -> str:
    d = Path.home() / "Documents" / "JARVIS"
    d.mkdir(parents=True, exist_ok=True)
    if hasattr(os, "startfile"):
        os.startfile(str(d))  # type: ignore[attr-defined]
        return f"Opened {d}"
    return f"Files are in {d}"
