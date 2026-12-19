import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

os.environ["JARVIS_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis import agent as agent_mod, config, fastpath, llm, tools, voice  # noqa: E402
from jarvis.memory import Memory  # noqa: E402


class FastPathTests(unittest.TestCase):
    def m(self, s):
        return fastpath.match(s)

    def test_open_english(self):
        f = self.m("Jarvis, please open Chrome")
        self.assertEqual((f.tool, f.args), ("open_app", {"name": "chrome"}))
        f = self.m("open youtube")
        self.assertEqual((f.tool, f.args["url"]), ("open_url", "https://www.youtube.com"))
        f = self.m("open github.com")
        self.assertEqual(f.tool, "open_url")

    def test_open_telugu(self):
        f = self.m("క్రోమ్ ఓపెన్ చేయి")
        self.assertEqual((f.tool, f.args), ("open_app", {"name": "chrome"}))
        f = self.m("యూట్యూబ్ తెరువు")
        self.assertEqual(f.tool, "open_url")
        f = self.m("notepad ఓపెన్ చేయండి")
        self.assertEqual(f.args, {"name": "notepad"})
        self.assertIsNone(self.m("మా అమ్మ యాప్ ఓపెన్ చేయి"))  # unknown Telugu name -> LLM

    def test_zero_width_joiner_is_ignored(self):
        f = self.m("నోట్\u200cప్యాడ్ ఓపెన్ చేయి")
        self.assertEqual(f.args, {"name": "notepad"})

    def test_volume(self):
        self.assertEqual(self.m("volume up").args["action"], "up")
        self.assertEqual(self.m("turn the volume down").args["action"], "down")
        self.assertEqual(self.m("set volume to 40").args, {"action": "set", "level": 40})
        self.assertEqual(self.m("mute").args["action"], "mute")
        self.assertEqual(self.m("వాల్యూమ్ పెంచు").args["action"], "up")
        self.assertEqual(self.m("వాల్యూమ్ తగ్గించు").args["action"], "down")

    def test_time_and_search(self):
        f = self.m("what time is it")
        self.assertEqual(f.tool, "get_time")
        self.assertIn("5:30 PM", f.after({"time": "5:30 PM", "date": "x"}))
        self.assertIn("5:30 PM", self.m("ఇప్పుడు టైమ్ ఎంత").after({"time": "5:30 PM", "date": "x"}))
        f = self.m("search for best laptops")
        self.assertIn("best%20laptops", f.args["url"])
        f = self.m("play lofi on youtube")
        self.assertIn("youtube.com/results", f.args["url"])
        self.assertIsNone(self.m("search my files for invoice"))

    def test_stop_and_hotkeys(self):
        self.assertEqual(self.m("stop").tool, "__stop__")
        self.assertEqual(self.m("ఆపు").tool, "__stop__")
        self.assertEqual(self.m("copy").args["keys"], "ctrl+c")

    def test_free_form_goes_to_llm(self):
        self.assertIsNone(self.m("explain how photosynthesis works"))
        self.assertIsNone(self.m("write a mail to my professor and open it in gmail"))

    def test_lang(self):
        self.assertEqual(fastpath.lang_of("hello"), "en")
        self.assertEqual(fastpath.lang_of("హలో జార్విస్"), "te")


class VoiceHelperTests(unittest.TestCase):
    def test_sentence_buffer(self):
        sb = voice.SentenceBuffer()
        out = []
        for piece in ["Sure, ", "opening Chrome now. ", "Anything else? ", "Yes"]:
            out += sb.feed(piece)
        out += sb.flush()
        self.assertEqual(out[0], "Sure, opening Chrome now.")
        self.assertEqual(" ".join(out), "Sure, opening Chrome now. Anything else? Yes")

    def test_decimal_not_split(self):
        sb = voice.SentenceBuffer()
        out = sb.feed("It is 3.5 degrees outside today. ") + sb.flush()
        self.assertEqual(out, ["It is 3.5 degrees outside today."])

    def test_telugu_sentence_end(self):
        sb = voice.SentenceBuffer()
        out = sb.feed("సరే, క్రోమ్ తెరుస్తున్నాను। ఇంకేమైనా? ") + sb.flush()
        self.assertEqual(len(out), 2)

    def test_clean_for_tts(self):
        self.assertEqual(voice.clean_for_tts("**Hi** see https://x.com/a 😀"), "Hi see link")

    def test_wake_word(self):
        self.assertEqual(voice.strip_wake_word("Jarvis, open chrome"), (True, "open chrome"))
        self.assertEqual(voice.strip_wake_word("Hey Jarvis what time is it"), (True, "what time is it"))
        self.assertEqual(voice.strip_wake_word("Harvis open notepad")[0], True)
        self.assertEqual(voice.strip_wake_word("open chrome"), (False, "open chrome"))
        self.assertEqual(voice.strip_wake_word("జార్విస్ క్రోమ్ ఓపెన్ చేయి"), (True, "క్రోమ్ ఓపెన్ చేయి"))


class SSETests(unittest.TestCase):
    def test_text_and_tool_calls(self):
        lines = [
            'data: {"choices":[{"delta":{"content":"Hel"}}]}',
            'data: {"choices":[{"delta":{"content":"lo"}}]}',
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"open_app","arguments":"{\\"na"}}]}}]}',
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"me\\":\\"chrome\\"}"}}]}}]}',
            ": keep-alive",
            "data: [DONE]",
        ]
        seen = []
        res = llm.parse_sse(lines, seen.append)
        self.assertEqual(res["content"], "Hello")
        self.assertEqual(seen, ["Hel", "lo"])
        fn = res["tool_calls"][0]["function"]
        self.assertEqual((fn["name"], json.loads(fn["arguments"])), ("open_app", {"name": "chrome"}))

    def test_cancel_stops_parsing(self):
        ev = threading.Event()
        ev.set()
        self.assertEqual(llm.parse_sse(['data: {"choices":[{"delta":{"content":"x"}}]}'], None, ev)["content"], "")


class ToolTests(unittest.TestCase):
    def setUp(self):
        tools.set_approver(None)

        @tools.tool("t_echo", "echo", {"n": {"type": "integer"}, "mode": {"type": "string", "enum": ["a", "b"]}}, ["n"])
        def t_echo(n, mode="a"):
            return {"n": n, "mode": mode}

        @tools.tool("t_danger", "danger", {"x": {"type": "string"}}, risk="high")
        def t_danger(x):
            return {"did": x}

    def test_validation(self):
        self.assertFalse(tools.run_tool("nope", {})["ok"])
        self.assertIn("missing", tools.run_tool("t_echo", {})["error"])
        self.assertIn("unexpected", tools.run_tool("t_echo", {"n": 1, "zzz": 2})["error"])
        self.assertIn("one of", tools.run_tool("t_echo", {"n": 1, "mode": "c"})["error"])
        self.assertEqual(tools.run_tool("t_echo", {"n": "7"})["n"], 7)
        self.assertFalse(tools.run_tool("t_echo", {"n": "abc"})["ok"])

    def test_high_risk_denied_without_approver(self):
        r = tools.run_tool("t_danger", {"x": "1"})
        self.assertFalse(r["ok"])
        self.assertTrue(r["denied"])

    def test_high_risk_with_approval(self):
        calls = []
        tools.set_approver(lambda t, d: calls.append((t, d)) or True)
        self.assertEqual(tools.run_tool("t_danger", {"x": "1"})["did"], "1")
        self.assertIn("t_danger", calls[0][1])
        tools.set_approver(lambda t, d: False)
        self.assertTrue(tools.run_tool("t_danger", {"x": "1"})["denied"])

    def test_risky_builtin_tools_are_gated(self):
        for name in ("run_command", "delete_file", "kill_process", "power"):
            self.assertEqual(tools.REGISTRY[name].risk, "high", name)
        self.assertTrue(tools.run_tool("run_command", {"command": "whoami"})["denied"])

    def test_safe_path(self):
        home = Path.home()
        self.assertEqual(tools.safe_path(str(home / "x.txt")), (home / "x.txt").resolve())
        with self.assertRaises(tools.ToolError):
            tools.safe_path("/etc/passwd")
        with self.assertRaises(tools.ToolError):
            tools.safe_path(str(home / ".." / ".." / "etc"))
        with self.assertRaises(tools.ToolError):
            tools.safe_path("")

    def test_file_tools_roundtrip(self):
        d = config.DATA_DIR / "t"
        p = d / "note.txt"
        self.assertTrue(tools.run_tool("write_file", {"path": str(p), "content": "హలో hello"})["ok"])
        self.assertEqual(tools.run_tool("read_file", {"path": str(p)})["text"], "హలో hello")
        r = tools.run_tool("write_file", {"path": str(p), "content": "again"})   # overwrite, no approver -> refused
        self.assertFalse(r["ok"])
        self.assertTrue(tools.run_tool("write_file", {"path": str(p), "content": "+", "append": True})["ok"])
        self.assertIn("note.txt", tools.run_tool("search_files", {"query": "note", "folder": str(d)})["matches"][0])
        self.assertIn("note.txt", tools.run_tool("list_files", {"path": str(d)})["items"])

    def test_schema_shape(self):
        for s in tools.schemas():
            self.assertEqual(s["type"], "function")
            self.assertIn("name", s["function"])
        self.assertGreater(len(tools.schemas()), 25)


class MemoryTests(unittest.TestCase):
    def test_all(self):
        m = Memory(Path(tempfile.mkdtemp()) / "t.db")
        m.add_message("user", "hi")
        m.add_message("assistant", "hello")
        self.assertEqual([x["role"] for x in m.recent(5)], ["user", "assistant"])
        m.add_fact("I study CSE")
        m.add_fact("I study CSE")
        self.assertEqual(m.facts(), ["I study CSE"])
        self.assertEqual(m.forget_fact("cse"), 1)
        m.add_macro("Good Morning", "open gmail and tell me the weather")
        self.assertEqual(m.macros(), {"good morning": "open gmail and tell me the weather"})
        m.log_action("open_app", {"name": "x"}, True, "ok")
        self.assertEqual(len(m.recent_actions()), 1)
        m.clear_history()
        self.assertEqual(m.recent(5), [])


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.mem = Memory(Path(tempfile.mkdtemp()) / "a.db")
        self.agent = agent_mod.Agent(self.mem)
        self.texts, self.statuses = [], []
        self._orig = llm.chat
        tools.set_approver(None)

    def tearDown(self):
        llm.chat = self._orig

    def run_agent(self, text):
        return self.agent.respond(text, threading.Event(), self.texts.append, self.statuses.append)

    def test_fast_path_never_calls_llm(self):
        llm.chat = lambda *a, **k: self.fail("LLM must not be called")
        out = self.run_agent("what time is it")
        self.assertIn("It's", out)

    def test_fast_path_reports_failure_honestly(self):
        llm.chat = lambda *a, **k: self.fail("no llm")
        orig = tools.REGISTRY["open_app"].fn

        def boom(name):
            raise tools.ToolError("simulated failure")
        tools.REGISTRY["open_app"].fn = boom
        try:
            out = self.run_agent("open notepad")   # the tool fails: JARVIS must say so, not claim success
        finally:
            tools.REGISTRY["open_app"].fn = orig
        self.assertIn("failed", out.lower())
        self.assertNotIn("Opened", out)

    def test_llm_tool_loop(self):
        replies = [
            {"content": "", "tool_calls": [{"id": "1", "type": "function",
                                            "function": {"name": "remember", "arguments": '{"fact": "likes tea"}'}}]},
            {"content": "Got it, I will remember that.", "tool_calls": []},
        ]
        seen = []

        def fake(messages, tl, lang, on_text=None, cancel=None):
            seen.append(messages)
            r = replies.pop(0)
            if r["content"] and on_text:
                on_text(r["content"])
            return r
        llm.chat = fake
        out = self.run_agent("remember that I like tea")
        self.assertEqual(out, "Got it, I will remember that.")
        self.assertEqual(self.mem.facts(), ["likes tea"])
        tool_msg = [m for m in seen[1] if m["role"] == "tool"][0]
        self.assertTrue(json.loads(tool_msg["content"])["ok"])

    def test_telugu_routes_to_te_order(self):
        langs = []
        llm.chat = lambda m, t, lang, on_text=None, cancel=None: langs.append(lang) or {"content": "సరే", "tool_calls": []}
        self.run_agent("నాకు ఒక జోక్ చెప్పు")
        self.assertEqual(langs, ["te"])

    def test_loop_detection(self):
        call = {"id": "1", "type": "function", "function": {"name": "get_time", "arguments": "{}"}}
        n = [0]

        def fake(m, t, lang, on_text=None, cancel=None):
            n[0] += 1
            if any("repeating yourself" in (x.get("content") or "") for x in m if x["role"] == "user"):
                return {"content": "I'm stuck.", "tool_calls": []}
            return {"content": "", "tool_calls": [call]}
        llm.chat = fake
        self.assertEqual(self.run_agent("keep checking the time forever please"), "I'm stuck.")
        self.assertLessEqual(n[0], 5)

    def test_taught_command_runs(self):
        self.mem.add_macro("good morning", "what time is it")
        llm.chat = lambda *a, **k: self.fail("macro maps to fast path")
        self.assertIn("It's", self.run_agent("Good morning"))

    def test_bad_tool_json_is_reported_to_model(self):
        replies = [{"content": "", "tool_calls": [{"id": "1", "type": "function",
                                                   "function": {"name": "get_time", "arguments": "{oops"}}]},
                   {"content": "done", "tool_calls": []}]
        seen = []

        def fake(m, t, lang, on_text=None, cancel=None):
            seen.append(m)
            return replies.pop(0)
        llm.chat = fake
        self.assertEqual(self.run_agent("tell me something unusual"), "done")
        self.assertFalse(json.loads([x for x in seen[1] if x["role"] == "tool"][0]["content"])["ok"])


class FreeOnlyPolicyTests(unittest.TestCase):
    def setUp(self):
        self._allow = config.ALLOW_PAID
        config.ALLOW_PAID = False

    def tearDown(self):
        config.ALLOW_PAID = self._allow

    def test_paid_and_unknown_blocked(self):
        P = config.Provider
        self.assertTrue(P("groq", "x", "k", "m", True).usable)
        self.assertFalse(P("deepseek", "x", "k", "m", False).usable)
        self.assertFalse(P("omniroute", "x", "k", "auto", False).usable)
        self.assertFalse(P("openrouter", "x", "k", "meta/llama:paid", True).usable)
        self.assertTrue(P("openrouter", "x", "k", "meta/llama:free", True).usable)
        self.assertFalse(P("groq", "x", "", "m", True).usable)          # no key
        self.assertIn("ALLOW_PAID", P("deepseek", "x", "k", "m", False).blocked_reason)

    def test_allow_paid_switch(self):
        config.ALLOW_PAID = True
        self.assertTrue(config.Provider("deepseek", "x", "k", "m", False).usable)

    def test_chat_never_calls_blocked_provider(self):
        for p in config.PROVIDERS.values():
            p.key = ""
        config.PROVIDERS["deepseek"].key = "sk-test-key-123456"
        called = []
        orig = llm.stream_chat
        llm.stream_chat = lambda *a, **k: called.append(1) or {"content": "x", "tool_calls": []}
        try:
            with self.assertRaises(llm.AllProvidersFailed) as cm:
                llm.chat([{"role": "user", "content": "hi"}], None, "te")
            self.assertEqual(called, [])
            self.assertIn("free-only", str(cm.exception))
            config.ALLOW_PAID = True
            self.assertEqual(llm.chat([{"role": "user", "content": "hi"}], None)["content"], "x")
        finally:
            llm.stream_chat = orig
            config.PROVIDERS["deepseek"].key = ""


class FreeApiTests(unittest.TestCase):
    def setUp(self):
        from jarvis import freeapis
        self.fa = freeapis
        self._get = freeapis._get

    def tearDown(self):
        self.fa._get = self._get

    def test_find(self):
        r = tools.run_tool("find_free_api", {"query": "what is the dollar to rupee exchange rate"})
        self.assertEqual(r["candidates"][0]["api"], "exchange_rate")

    def test_call_with_fake_network(self):
        self.fa._get = lambda url, params=None: {"result": "success", "rates": {"INR": 83.5}, "time_last_update_utc": "now"}
        r = tools.run_tool("call_free_api", {"api": "exchange_rate", "query": "usd", "option": "inr"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["rate"], 83.5)
        self.assertTrue(r["UNTRUSTED_WEB_CONTENT"])

    def test_bad_shape_is_reported(self):
        self.fa._get = lambda url, params=None: {}
        r = tools.run_tool("call_free_api", {"api": "dictionary", "query": "x"})
        self.assertFalse(r["ok"])

    def test_unknown_api_rejected(self):
        self.assertFalse(tools.run_tool("call_free_api", {"api": "evil_site"})["ok"])


class TaskTests(unittest.TestCase):
    def test_reminders_persist_and_fire_once(self):
        import time
        path = Path(tempfile.mkdtemp()) / "t.db"
        m = Memory(path)
        m.add_task("stretch", time.time() - 1)
        m.add_task("later", time.time() + 3600)
        m.add_task("no reminder")
        m2 = Memory(path)                       # simulates a restart
        due = m2.due_tasks(time.time())
        self.assertEqual([d["text"] for d in due], ["stretch"])
        m2.mark_notified(due[0]["id"])
        self.assertEqual(m2.due_tasks(time.time()), [])
        self.assertEqual(len(m2.tasks()), 3)
        self.assertEqual(m2.complete_task("later"), 1)
        self.assertEqual(len(m2.tasks()), 2)

    def test_scheduler_fires_callback(self):
        import time
        m = Memory(Path(tempfile.mkdtemp()) / "s.db")
        m.add_task("ping", time.time() - 1)
        fired = []
        s = agent_mod.Scheduler(m, fired.append)
        s.mem.due_tasks = m.due_tasks
        t0 = time.time()
        for t in m.due_tasks(time.time()):
            m.mark_notified(t["id"])
            s.on_due(t["text"])
        self.assertEqual(fired, ["ping"])


class ConfigTests(unittest.TestCase):
    def test_provider_enable_logic(self):
        p = config.Provider("groq", "x", "", "m", True)
        self.assertFalse(p.enabled)
        self.assertTrue(config.Provider("groq", "x", "k", "m", True).enabled)

    def test_chat_with_no_provider_raises_clearly(self):
        for p in config.PROVIDERS.values():
            p.key = ""
        os.environ.pop("OMNIROUTE_BASE_URL", None)
        with self.assertRaises(llm.AllProvidersFailed) as cm:
            llm.chat([{"role": "user", "content": "hi"}], None)
        self.assertIn("free API key", str(cm.exception))


if __name__ == "__main__":
    unittest.main(verbosity=1)
