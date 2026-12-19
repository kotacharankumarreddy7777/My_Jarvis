"""Intent and entity extraction for command understanding.

Deterministic, dependency-free NLP that maps free text to:
  - an intent (one of a fixed catalog)
  - named entities (app, url, city, time, quantity, file, ...)
  - missing required details (so JARVIS can ask instead of guessing)
  - an ambiguity flag (multiple plausible parses)

Used by the fast-path router and the mission planner so common commands
resolve without calling the LLM, while free-form language still reaches it.
"""
from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Optional

from .fastpath import SITES, TE_ALIASES, lang_of, norm

# ---------------------------------------------------------------- intent catalog

INTENTS = {
    "open_app": "open or launch an application",
    "open_url": "open a website",
    "web_search": "search the web",
    "get_time": "ask the current time or date",
    "get_weather": "ask the weather",
    "volume": "adjust system volume",
    "brightness": "adjust screen brightness",
    "media": "media playback control",
    "screenshot": "take a screenshot",
    "lock_screen": "lock the screen",
    "press_keys": "press a keyboard shortcut",
    "type_text": "type text into the active window",
    "scroll": "scroll the active window",
    "list_files": "list files in a folder",
    "read_file": "read a file",
    "write_file": "create or edit a text file",
    "open_file": "open a file with its default program",
    "search_files": "find files by name",
    "delete_file": "delete a file",
    "make_document": "create a document/spreadsheet/presentation/pdf",
    "read_document": "read a document file",
    "send_email": "send an email",
    "draft_email": "draft an email",
    "compose_email": "compose an email in the user's mail app",
    "read_inbox": "read the inbox",
    "add_contact": "save a contact",
    "find_contact": "look up a contact",
    "whatsapp_message": "open WhatsApp with a pre-filled message",
    "plan_trip": "plan a trip",
    "open_travel_site": "open an official travel booking page",
    "record_booking": "save a booking reference",
    "list_trips": "list saved trips",
    "trip_itinerary": "show trip details",
    "power": "shut down / restart / sleep the laptop",
    "kill_process": "force-quit a process",
    "run_command": "run a PowerShell command",
    "create_mission": "plan a multi-step mission",
    "run_mission": "run an approved mission",
    "mission_status": "check a mission's status",
    "list_missions": "list missions",
    "pause_mission": "pause a mission",
    "resume_mission": "resume a mission",
    "cancel_mission": "cancel a mission",
    "edit_mission_step": "edit a mission step",
    "kb_add": "add documents to the knowledge base",
    "kb_search": "search the knowledge base",
    "kb_sources": "list knowledge base sources",
    "kb_remove": "remove a knowledge base source",
    "kb_add_url": "add a web page to the knowledge base",
    "research_collect": "research a topic with citations",
    "remember": "remember a fact about the user",
    "forget": "forget a remembered fact",
    "teach_command": "teach a custom command",
    "forget_command": "remove a taught command",
    "add_task": "add a to-do item",
    "remind_me": "set a reminder",
    "list_tasks": "list to-do items",
    "complete_task": "mark a to-do done",
    "delegate": "delegate to a specialist agent",
    "team_run": "run several agents in parallel",
    "agent_status": "show agent status",
    "describe_screen": "describe what is on screen",
    "ui_elements": "list screen controls",
    "ui_click": "click a screen control",
    "mouse_click": "click at screen coordinates",
    "system_info": "show system information",
    "list_windows": "list open windows",
    "focus_window": "focus a window",
    "minimize_all": "minimize all windows",
    "clipboard_get": "read the clipboard",
    "clipboard_set": "set the clipboard",
    "mcp_servers": "list MCP servers",
    "find_free_api": "find a free public API",
    "call_free_api": "call a free public API",
    "git_status": "show git status",
    "git_diff": "show git diff",
    "git_log": "show git log",
    "git_commit": "commit git changes",
    "git_push": "push git changes",
    "project_tree": "show a project tree",
    "code_search": "search code",
    "run_tests": "run project tests",
    "stop": "stop/interrupt",
    "unknown": "no recognized intent",
}

# intents that need a target entity before they can run
REQUIRED_TARGET = {
    "open_app": ("app", "which app should I open?"),
    "open_url": ("url", "which website should I open?"),
    "web_search": ("query", "what should I search for?"),
    "get_weather": ("city", "which city's weather?"),
    "volume": ("level", "what volume level?"),
    "brightness": ("level", "what brightness level?"),
    "press_keys": ("keys", "which keys should I press?"),
    "type_text": ("text", "what should I type?"),
    "list_files": ("path", "which folder should I list?"),
    "read_file": ("path", "which file should I read?"),
    "write_file": ("path", "which file should I write?"),
    "open_file": ("path", "which file should I open?"),
    "delete_file": ("path", "which file should I delete?"),
    "search_files": ("query", "what filename should I search for?"),
    "make_document": ("content", "what should the document contain?"),
    "send_email": ("to", "who should I send the email to?"),
    "draft_email": ("to", "who should I draft the email to?"),
    "compose_email": ("to", "who should I compose the email to?"),
    "plan_trip": ("destination", "where should I plan a trip to?"),
    "open_travel_site": ("trip", "which trip should I open a site for?"),
    "record_booking": ("trip", "which trip should I record the booking for?"),
    "record_booking_entity": ("reference", "what is the booking reference?"),
    "create_mission": ("goal", "what is the mission goal?"),
    "run_mission": ("mission_id", "which mission should I run?"),
    "mission_status": ("mission_id", "which mission should I check?"),
    "pause_mission": ("mission_id", "which mission should I pause?"),
    "resume_mission": ("mission_id", "which mission should I resume?"),
    "cancel_mission": ("mission_id", "which mission should I cancel?"),
    "edit_mission_step": ("step", "which mission step should I edit?"),
    "kb_add": ("path", "which file or folder should I add?"),
    "kb_search": ("query", "what should I search for in the knowledge base?"),
    "kb_remove": ("source", "which source should I remove?"),
    "kb_add_url": ("url", "which web page should I add?"),
    "research_collect": ("topic", "what topic should I research?"),
    "remember": ("fact", "what should I remember?"),
    "forget": ("text", "what should I forget?"),
    "teach_command": ("trigger", "what phrase should trigger the command?"),
    "forget_command": ("trigger", "which taught command should I remove?"),
    "add_task": ("text", "what is the to-do item?"),
    "remind_me": ("message", "what is the reminder message?"),
    "complete_task": ("which", "which to-do item should I mark done?"),
    "delegate": ("agent", "which agent should I delegate to?"),
    "team_run": ("jobs", "which jobs should I run in parallel?"),
    "kill_process": ("name", "which process should I kill?"),
    "run_command": ("command", "which command should I run?"),
    "describe_screen": ("question", "what should I ask about the screen?"),
    "ui_click": ("name", "which control should I click?"),
    "mouse_click": ("coordinates", "where should I click?"),
    "focus_window": ("title", "which window should I focus?"),
    "run_tests": ("command", "which test command should I run?"),
    "project_tree": ("path", "which project folder?"),
    "code_search": ("pattern", "what should I search for?"),
    "git_commit": ("message", "what is the commit message?"),
    "git_status": ("path", "which project folder?"),
    "git_diff": ("path", "which project folder?"),
    "git_log": ("path", "which project folder?"),
    "git_push": ("path", "which project folder?"),
}


@dataclass
class Entity:
    """One extracted named entity."""
    kind: str          # app | url | city | time | quantity | file | person | ...
    value: str
    confidence: float  # 0..1
    span: tuple[int, int]  # (start, end) in the normalized text


@dataclass
class Intent:
    """Parsed result of a user utterance."""
    text: str
    lang: str
    intent: str
    confidence: float
    entities: list[Entity] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # entity kinds still needed
    ambiguous: bool = False
    candidates: list[dict] = field(default_factory=list)  # alternative parses
    raw: dict = field(default_factory=dict)  # fastpath result if any


# ---------------------------------------------------------------- extractors

_URL = re.compile(r"https?://\S+|[\w-]+(\.[\w-]+)+(/\S*)?")
_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", re.I)
_CITY_HINT = re.compile(r"(?:in|at|for)\s+([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)*)")
_QUANTITY = re.compile(r"\b(\d{1,3})\s*(percent|%|level)?\b")


def _extract_url(text: str) -> Optional[Entity]:
    m = _URL.search(text)
    if not m:
        return None
    return Entity("url", m.group(0), 0.9, (m.start(), m.end()))


def _extract_city(text: str) -> Optional[Entity]:
    m = _CITY_HINT.search(text)
    if m:
        return Entity("city", m.group(1), 0.7, (m.start(), m.end()))
    return None


def _extract_quantity(text: str) -> Optional[Entity]:
    m = _QUANTITY.search(text)
    if m:
        return Entity("quantity", m.group(1), 0.6, (m.start(), m.end()))
    return None


def _extract_app(text: str) -> Optional[Entity]:
    # Telugu-script app aliases (spaces removed) -> english name
    key = re.sub(r"\s+", "", text)
    if key in TE_ALIASES:
        return Entity("app", TE_ALIASES[key], 0.95, (0, len(text)))
    for alias, target in TE_ALIASES.items():
        if alias in key:
            return Entity("app", target, 0.8, (0, len(text)))
    return None


# ---------------------------------------------------------------- intent rules

# (intent, patterns, required_entity_kind, confidence)
_RULES = [
    ("stop", r"^(stop|cancel|quiet|shut up|enough|be quiet|stop talking|ஆпу|आपु|चालु|आगु)$", None, 1.0),
    ("get_time", r"\b(what('s| is) )?(the )?(current )?time|what time is it|tell me the time|टाइम|समय|ఇప్పుడు|ఈروز|टाइम एंट|समय एंट\b", None, 0.95),
    ("get_weather", r"\bweather\b|वायु|ಹাওಾ|వాతావరణం|ہوا", "city", 0.9),
    ("volume", r"\bvolume\b|लautstärke|शब्द|வால్యూమ్|வாலியूम|வாலியூம்|অনেক|আওয়াজ|サウンド|볼륨\b", None, 0.85),
    ("brightness", r"\bbrightness\b|चमक|ಬ್ರೈಟ್|பிரகாசం| प्रकाश\b", None, 0.85),
    ("screenshot", r"\bscreen ?shot\b|capture (the |my )?screen|ஸ்க்ரீன்ஷாட்|Скриншот|스크린샷\b", None, 0.9),
    ("lock_screen", r"\block( the| my)?( screen| laptop| pc| computer)?\b|லாக்| 락|लॉक\b", None, 0.9),
    ("web_search", r"\b(search(?: google)?(?: for)?|google|look up)\s+(.+)", "query", 0.9),
    ("open_app", r"\b(open|launch|start|run|go to)\s+(.+)", "app", 0.9),
    ("close_app", r"\b(close|quit|exit|kill)\s+(?:the\s+)?(.+)", "app", 0.85),
    ("make_document", r"\b(make|create|write|draft)\s+(a |an )?(word|excel|powerpoint|pptx|docx|xlsx|pdf|html|markdown|report|letter|resume|csv|document)\b", None, 0.85),
    ("send_email", r"\b(send|write|draft|compose)\s+(an |a )?email\b", "to", 0.85),
    ("create_mission", r"\b(create|plan|start|run)\s+(a |an )?mission\b", "goal", 0.85),
    ("remember", r"\b(remember|memorize|note that|save that)\b", "fact", 0.8),
]


def _rule_based(text: str) -> Optional[Intent]:
    low = text.lower()
    best: Optional[Intent] = None
    for intent, pattern, required, conf in _RULES:
        m = re.search(pattern, low)
        if not m:
            continue
        entities: list[Entity] = []
        if required == "app":
            e = _extract_app(text)
            if e:
                entities.append(e)
        elif required == "url":
            e = _extract_url(text)
            if e:
                entities.append(e)
        elif required == "city":
            e = _extract_city(text)
            if e:
                entities.append(e)
        elif required == "quantity":
            e = _extract_quantity(text)
            if e:
                entities.append(e)
        elif required in ("query", "goal", "fact", "text", "to", "content", "mission_id", "step",
                          "trip", "reference", "trigger", "which", "path", "name",
                          "coordinates", "level", "pattern", "agent", "jobs", "command",
                          "person", "file"):
            # extracted below from fastpath args if present
            pass
        missing = []
        if required and required not in {e.kind for e in entities}:
            missing.append(required)
        cand = Intent(
            text=text, lang=lang_of(text), intent=intent, confidence=conf,
            entities=entities, missing=missing, ambiguous=False,
            raw={"rule": pattern},
        )
        if best is None or conf > best.confidence:
            best = cand
    return best


def extract_intent(text: str) -> Intent:
    """Extract intent and entities from user text.

    First tries deterministic rules (fast, no network). Falls back to the
    existing fastpath router for common commands, then marks unknown.
    """
    text = text.strip()
    if not text:
        return Intent(text="", lang="en", intent="unknown", confidence=0.0,
                      missing=[], ambiguous=False)

    # --- fastpath deterministic match ---
    fp = None
    try:
        from .fastpath import match as _match
        fp = _match(text)
    except Exception:
        fp = None

    if fp:
        entities: list[Entity] = []
        if fp.tool == "open_app":
            entities.append(Entity("app", fp.args.get("name", ""), 0.95, (0, len(text))))
        elif fp.tool == "open_url":
            entities.append(Entity("url", fp.args.get("url", ""), 0.95, (0, len(text))))
        elif fp.tool == "web_search":
            u = fp.args.get("url", "")
            q = urllib.parse.unquote(u.split("q=", 1)[-1]) if "q=" in u else u
            entities.append(Entity("query", q, 0.9, (0, len(text))))
        elif fp.tool == "get_time":
            pass
        elif fp.tool == "get_weather":
            c = fp.args.get("city")
            if c:
                entities.append(Entity("city", c, 0.9, (0, len(text))))
        elif fp.tool == "volume":
            entities.append(Entity("quantity", str(fp.args.get("level", "")), 0.8, (0, len(text))))
        elif fp.tool == "brightness":
            entities.append(Entity("quantity", str(fp.args.get("level", "")), 0.8, (0, len(text))))
        elif fp.tool == "press_keys":
            entities.append(Entity("keys", fp.args.get("keys", ""), 0.9, (0, len(text))))
        elif fp.tool == "type_text":
            entities.append(Entity("text", fp.args.get("text", ""), 0.95, (0, len(text))))
        if fp.tool == "__stop__" or fp.tool == "stop":
            return Intent(text=text, lang=lang_of(text), intent="stop", confidence=1.0,
                          missing=[], ambiguous=False, raw={"tool": fp.tool})

        missing: list[str] = []
        required = REQUIRED_TARGET.get(fp.tool)
        if required:
            kind, _q = required
            if kind not in {e.kind for e in entities}:
                missing.append(kind)

        return Intent(text=text, lang=lang_of(text), intent=fp.tool, confidence=0.9,
                      entities=entities, missing=missing, ambiguous=False,
                      raw={"tool": fp.tool, "args": fp.args})

    # --- rule-based fallback ---
    rule = _rule_based(text)
    if rule:
        return rule

    # --- unknown: still extract any entities present ---
    entities: list[Entity] = []
    for extractor in (_extract_city, _extract_url, _extract_app, _extract_quantity):
        try:
            e = extractor(text)
            if e:
                entities.append(e)
        except Exception:
            continue

    return Intent(text=text, lang=lang_of(text), intent="unknown", confidence=0.0,
                  entities=entities, missing=[], ambiguous=False, raw={})


def missing_detail_question(intent: Intent) -> Optional[str]:
    """Return a clarifying question for the first missing required detail, else None."""
    if not intent.missing:
        return None
    kind = intent.missing[0]
    kind = kind.replace("_", " ")
    # friendly phrasing
    phrases = {
        "app": "Which app should I open?",
        "url": "Which website should I open?",
        "query": "What should I search for?",
        "city": "Which city's weather?",
        "level": "What level (0-100)?",
        "keys": "Which keys should I press?",
        "text": "What should I type?",
        "path": "Which file or folder?",
        "content": "What should the document contain?",
        "to": "Who should I send it to?",
        "goal": "What is the mission goal?",
        "topic": "What topic should I research?",
        "fact": "What should I remember?",
        "trigger": "What phrase triggers the command?",
        "message": "What is the reminder message?",
        "mission_id": "Which mission?",
        "step": "Which mission step?",
        "trip": "Which trip?",
        "reference": "What is the booking reference?",
        "name": "What is the process name?",
        "command": "Which command?",
        "question": "What should I ask about the screen?",
        "coordinates": "Where should I click (x, y)?",
        "title": "Which window?",
        "which": "Which item?",
        "agent": "Which agent?",
        "jobs": "Which jobs?",
        "person": "Which person?",
        "file": "Which file?",
    }
    return phrases.get(kind, f"Please specify {kind}.")


def summarize_intent(intent: Intent) -> str:
    """Human-readable one-line summary of the parsed intent."""
    parts = [f"intent={intent.intent}", f"conf={intent.confidence:.2f}"]
    if intent.entities:
        parts.append("entities=" + ", ".join(f"{e.kind}={e.value}" for e in intent.entities[:3]))
    if intent.missing:
        parts.append("missing=" + ", ".join(intent.missing))
    if intent.ambiguous:
        parts.append("ambiguous=true")
    return " | ".join(parts)


def slot_fill(intent: Intent, user_text: str) -> Intent:
    """Fill missing slots from a follow-up user utterance.

    Re-extracts intent on the new text and merges any newly-found entities
    that satisfy missing slots, returning an updated Intent.
    """
    nxt = extract_intent(user_text)
    merged = Intent(
        text=intent.text + " || " + user_text,
        lang=intent.lang or nxt.lang,
        intent=intent.intent if intent.intent != "unknown" else nxt.intent,
        confidence=min(intent.confidence + 0.1, 1.0),
        entities=list(intent.entities),
        missing=list(intent.missing),
        ambiguous=intent.ambiguous,
        raw={**intent.raw, "followup": nxt.raw},
    )
    for e in nxt.entities:
        if any(ex.kind == e.kind for ex in merged.entities):
            continue
        merged.entities.append(e)
    still = set()
    for m in merged.missing:
        if not any(e.kind == m for e in merged.entities):
            still.add(m)
    merged.missing = sorted(still)
    return merged
