"""Mission Studio: describe an outcome; JARVIS drafts a plan (steps for specialist agents, with dependencies);
YOU approve the plan; steps run in dependency order (in parallel when independent); state is saved in SQLite so a crash/restart
can resume. Editing a step after approval cancels the approval, so what runs is always exactly what you approved."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time

from . import agents, hardware, intent, llm, tools
from .memory import Memory
from .tools import ToolError, tool

log = logging.getLogger("jarvis.missions")

PLANNER_PROMPT = """You plan work for JARVIS. Break the user's goal into 1-7 steps for these specialist agents:
{agents}
Reply with ONLY JSON: {"steps":[{"agent":"researcher","task":"complete self-contained instruction","depends_on":[],"risk":"low","capabilities":["web_search"],"expected_output":"a list of sources with URLs"}]}
depends_on lists earlier step numbers (0-based) whose results this step needs. Use few steps; independent steps run in parallel.
risk is one of: read, low, high. capabilities lists tools the step needs. expected_output describes what the step produces.
Never plan purchases, payments or sending messages unless the goal says so (those still need the user's approval later)."""


def parse_plan(text: str) -> list[dict]:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ToolError("the planner did not return JSON")
    try:
        steps = json.loads(m.group(0))["steps"]
    except (ValueError, KeyError, TypeError):
        raise ToolError("the planner returned an invalid plan")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
        raise ToolError("a plan needs between 1 and 8 steps")
    out = []
    for i, s in enumerate(steps):
        if not isinstance(s, dict) or s.get("agent") not in agents.SPECS or not str(s.get("task", "")).strip():
            raise ToolError(f"step {i} has an unknown agent or an empty task")
        deps = s.get("depends_on", [])
        if not isinstance(deps, list) or any(not isinstance(d, int) or not 0 <= d < i for d in deps):
            raise ToolError(f"step {i} depends on a step that does not come before it")
        out.append({
            "agent": s["agent"],
            "task": str(s["task"]).strip(),
            "depends_on": deps,
            "risk": str(s.get("risk", "low")),
            "capabilities": list(s.get("capabilities", [])),
            "expected_output": str(s.get("expected_output", "")),
        })
    return out


def llm_planner(goal: str) -> list[dict]:
    desc = "\n".join(f"- {n}: {s.role}" for n, s in agents.SPECS.items())
    res = llm.chat([{"role": "system", "content": PLANNER_PROMPT.format(agents=desc)}, {"role": "user", "content": goal}], None)
    return parse_plan(res["content"])


def plan_sha(plan: list[dict]) -> str:
    return hashlib.sha256(json.dumps(plan, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


class MissionManager:
    def __init__(self, mem: Memory, planner=llm_planner, runner=agents.run_agent):
        self.mem, self.planner, self.runner = mem, planner, runner
        self._threads: dict[int, threading.Thread] = {}
        self._cancel: dict[int, threading.Event] = {}
        self._pause: dict[int, threading.Event] = {}
        self.recover()

    # ---- persistence helpers
    def get(self, mid: int) -> dict:
        r = self.mem._query("SELECT id, goal, status, plan, version, approved_sha, result, ts FROM missions WHERE id=?", (mid,))
        if not r:
            raise ToolError("no such mission")
        i, goal, status, plan, version, sha, result, ts = r[0]
        plan_obj = json.loads(plan)
        steps_db = self.mem._query("SELECT idx, agent, task, deps, status, result FROM mission_steps WHERE mission_id=? ORDER BY idx", (mid,))
        step_meta = {s["agent"]: s for s in plan_obj}  # lookup by agent? no—by idx
        # build idx -> meta from plan
        meta_by_idx = {s.get("idx", n): s for n, s in enumerate(plan_obj)}
        steps = []
        for a, b, c, d, e, f in steps_db:
            meta = meta_by_idx.get(a, {})
            steps.append({"idx": a, "agent": b, "task": c, "depends_on": json.loads(d), "status": e, "result": f,
                          "risk": meta.get("risk", "low"), "capabilities": meta.get("capabilities", []),
                          "expected_output": meta.get("expected_output", "")})
        versions = self.mem._query("SELECT version, sha, created, approved FROM plan_versions WHERE mission_id=? ORDER BY version", (mid,))
        return {"id": i, "goal": goal, "status": status, "version": version,
                "approved": sha == plan_sha(plan_obj), "result": result,
                "plan_versions": [{"version": v, "sha": s, "created": c, "approved": bool(a)} for v, s, c, a in versions],
                "steps": steps}

    def list(self) -> list[dict]:
        return [{"id": i, "goal": g[:80], "status": s} for i, g, s in
                self.mem._query("SELECT id, goal, status FROM missions ORDER BY id DESC LIMIT 30")]

    def recover(self) -> None:
        """After a crash/restart: anything that was 'running' becomes 'interrupted' and can be resumed."""
        self.mem._exec("UPDATE missions SET status='interrupted' WHERE status='running'")
        self.mem._exec("UPDATE mission_steps SET status='pending' WHERE status='running'")

    # ---- lifecycle
    def create(self, goal: str) -> dict:
        plan = self.planner(goal)
        plan_json = json.dumps(plan, ensure_ascii=False)
        sha = plan_sha(plan)
        mid = self.mem._exec("INSERT INTO missions(ts,goal,status,plan,version) VALUES(?,?,?,?,?)",
                             (time.time(), goal, "awaiting_approval", plan_json, 1)).lastrowid
        self.mem._exec("INSERT INTO plan_versions(mission_id,version,plan,sha,created,approved) VALUES(?,?,?,?,?,0)",
                       (mid, 1, plan_json, sha, time.time()))
        for i, s in enumerate(plan):
            self.mem._exec("INSERT INTO mission_steps(mission_id,idx,agent,task,deps,status) VALUES(?,?,?,?,?,'pending')",
                           (mid, i, s["agent"], s["task"], json.dumps(s["depends_on"])))
        return self.get(mid)

    def _plan(self, mid: int) -> list[dict]:
        return [dict(s) for s in self.get(mid)["steps"]]

    def edit_step(self, mid: int, idx: int, task: str) -> dict:
        m = self.get(mid)
        if m["status"] == "running":
            raise ToolError("pause the mission before editing it")
        if not task.strip() or not any(s["idx"] == idx for s in m["steps"]):
            raise ToolError("bad step number or empty task")
        self.mem._exec("UPDATE mission_steps SET task=?, status='pending', result=NULL WHERE mission_id=? AND idx=?", (task.strip(), mid, idx))
        # new plan version: increment, store, invalidate approval
        new_version = (m["version"] or 1) + 1
        plan = self._plan(mid)
        plan_json = json.dumps(plan, ensure_ascii=False)
        sha = plan_sha(plan)
        self.mem._exec("UPDATE missions SET plan=?, version=?, approved_sha=NULL, status='awaiting_approval' WHERE id=?",
                       (plan_json, new_version, mid))
        self.mem._exec("INSERT INTO plan_versions(mission_id,version,plan,sha,created,approved) VALUES(?,?,?,?,?,0)",
                       (mid, new_version, plan_json, sha, time.time()))
        return self.get(mid)

    def approve(self, mid: int) -> None:
        r = self.mem._query("SELECT plan, version FROM missions WHERE id=?", (mid,))
        if not r:
            raise ToolError("no such mission")
        plan_obj = json.loads(r[0][0])
        version = r[0][1]
        sha = plan_sha(plan_obj)
        self.mem._exec("UPDATE missions SET approved_sha=? WHERE id=?", (sha, mid))
        self.mem._exec("UPDATE plan_versions SET approved=1 WHERE mission_id=? AND version=?", (mid, version))

    def start(self, mid: int) -> dict:
        m = self.get(mid)
        if m["status"] == "running":
            raise ToolError("already running")
        if not m["approved"]:
            raise ToolError("the current plan has not been approved")
        self.mem._exec("UPDATE missions SET status='running' WHERE id=?", (mid,))
        self._cancel[mid], self._pause[mid] = threading.Event(), threading.Event()
        t = threading.Thread(target=self._run, args=(mid,), daemon=True, name=f"mission-{mid}")
        self._threads[mid] = t
        t.start()
        return self.get(mid)

    def pause(self, mid: int) -> None:
        if mid in self._pause:
            self._pause[mid].set()

    def cancel(self, mid: int) -> None:
        if mid in self._cancel:
            self._cancel[mid].set()
        self.mem._exec("UPDATE missions SET status='cancelled' WHERE id=? AND status IN ('running','paused','interrupted','awaiting_approval')", (mid,))

    def wait(self, mid: int, timeout: float = 30) -> None:
        t = self._threads.get(mid)
        if t:
            t.join(timeout)

    # ---- execution
    def _run(self, mid: int) -> None:
        cancel, pause = self._cancel[mid], self._pause[mid]
        workers = max(1, hardware.PROFILE.max_parallel_agents)
        running: dict[int, threading.Thread] = {}
        lock = threading.Lock()

        def do_step(s: dict, results: dict[int, str]):
            ctx = "\n\n".join(f"[step {d}] {results.get(d, '')[:1500]}" for d in s["depends_on"])
            self.mem._exec("UPDATE mission_steps SET status='running', started=? WHERE mission_id=? AND idx=?", (time.time(), mid, s["idx"]))
            r = self.runner(s["agent"], s["task"], cancel, ctx)
            st = "done" if r["ok"] else ("cancelled" if cancel.is_set() else "failed")
            self.mem._exec("UPDATE mission_steps SET status=?, result=?, ended=? WHERE mission_id=? AND idx=?",
                           (st, r["result"][:6000], time.time(), mid, s["idx"]))

        try:
            while True:
                steps = self.get(mid)["steps"]
                results = {s["idx"]: (s["result"] or "") for s in steps if s["status"] == "done"}
                status = {s["idx"]: s["status"] for s in steps}
                with lock:
                    for i in [i for i, t in running.items() if not t.is_alive()]:
                        running.pop(i)
                if cancel.is_set():
                    break
                if any(v == "failed" for v in status.values()) and not running:
                    break
                if all(v == "done" for v in status.values()):
                    break
                if pause.is_set():
                    if not running:
                        self.mem._exec("UPDATE missions SET status='paused' WHERE id=?", (mid,))
                        return
                else:
                    ready = [s for s in steps if status[s["idx"]] == "pending" and s["idx"] not in running
                             and all(status.get(d) == "done" for d in s["depends_on"])]
                    for s in ready[: max(0, workers - len(running))]:
                        t = threading.Thread(target=do_step, args=(s, results), daemon=True)
                        running[s["idx"]] = t
                        t.start()
                if not running and not pause.is_set() and not [s for s in steps if status[s["idx"]] == "pending"]:
                    break
                if not running and not pause.is_set() and not ready:
                    break  # nothing can run (a dependency failed)
                time.sleep(0.05)
            for t in list(running.values()):
                t.join(5)
            final = self.get(mid)
            states = [s["status"] for s in final["steps"]]
            if cancel.is_set():
                status_final = "cancelled"
            elif all(x == "done" for x in states):
                status_final = "done"
            else:
                status_final = "failed"
            result = "\n\n".join(f"Step {s['idx']} ({s['agent']}, {s['status']}): {(s['result'] or '')[:800]}" for s in final["steps"])
            self.mem._exec("UPDATE missions SET status=?, result=? WHERE id=?", (status_final, result, mid))
        except Exception:
            log.exception("mission %s crashed", mid)
            self.mem._exec("UPDATE missions SET status='failed' WHERE id=?", (mid,))


_mgr: MissionManager | None = None


def manager() -> MissionManager:
    if _mgr is None:
        raise ToolError("missions are not initialised")
    return _mgr


def register(mem: Memory) -> MissionManager:
    global _mgr
    _mgr = MissionManager(mem)

    def fmt(m: dict) -> dict:
        return {"mission_id": m["id"], "status": m["status"], "approved": m["approved"],
                "plan": [f"{s['idx']}. [{s['agent']}] {s['task']}" + (f" (after {s['depends_on']})" if s["depends_on"] else "") + f"  <{s['status']}>"
                         for s in m["steps"]]}

    @tool("create_mission", "Plan a larger goal as steps for specialist agents. Returns a plan for the user to review; nothing runs yet. "
      "If the goal lacks required details, returns a clarifying question instead.",
          {"goal": {"type": "string"}}, level=1)
    def create_mission(goal: str) -> dict:
        parsed = intent.extract_intent(goal)
        if parsed.intent == "create_mission" and parsed.missing:
            return {"ok": False, "missing": parsed.missing,
                    "question": intent.missing_detail_question(parsed),
                    "summary": intent.summarize_intent(parsed)}
        return fmt(manager().create(goal))

    @tool("run_mission", "Run a planned mission after the user approves the exact plan shown. Steps run in the background.",
          {"mission_id": {"type": "integer"}}, risk="high", level=3, own_approval=True)
    def run_mission(mission_id: int) -> dict:
        m = manager().get(mission_id)
        if m["status"] == "running":
            raise ToolError("already running")
        plan = "\n".join(f"{s['idx']}. [{s['agent']}] {s['task']}" for s in m["steps"])
        if not tools.request_approval("Run this mission plan?", f"Goal: {m['goal']}\n\n{plan}", level=3, expires_in=90.0):
            return {"ok": False, "error": "The user denied running this mission.", "denied": True}
        manager().approve(mission_id)
        return fmt(manager().start(mission_id))

    @tool("mission_status", "Show a mission's status, steps and results.", {"mission_id": {"type": "integer"}}, risk="read")
    def mission_status(mission_id: int) -> dict:
        m = manager().get(mission_id)
        return {**fmt(m), "result": (m["result"] or "")[:3000]}

    @tool("list_missions", "List recent missions.", {}, risk="read")
    def list_missions() -> dict:
        return {"missions": manager().list()}

    @tool("pause_mission", "Pause a running mission after its current steps finish.", {"mission_id": {"type": "integer"}}, level=1)
    def pause_mission(mission_id: int) -> dict:
        manager().pause(mission_id)
        return {"pausing": mission_id}

    @tool("resume_mission", "Resume a paused or interrupted mission (the approved plan must be unchanged).",
          {"mission_id": {"type": "integer"}}, level=1)
    def resume_mission(mission_id: int) -> dict:
        return fmt(manager().start(mission_id))

    @tool("cancel_mission", "Cancel a mission.", {"mission_id": {"type": "integer"}}, level=1)
    def cancel_mission(mission_id: int) -> dict:
        manager().cancel(mission_id)
        return {"cancelled": mission_id}

    @tool("edit_mission_step", "Change the task of one step. This removes the approval, so the user must approve the plan again.",
          {"mission_id": {"type": "integer"}, "step": {"type": "integer"}, "task": {"type": "string"}}, level=1)
    def edit_mission_step(mission_id: int, step: int, task: str) -> dict:
        return fmt(manager().edit_step(mission_id, step, task))

    return _mgr
