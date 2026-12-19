"""Builds the whole UI once so typos / undefined names / bad wiring are caught without a display.
With PySide6 installed it uses the real Qt (offscreen); without it, light stand-in classes are used."""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

os.environ["JARVIS_DATA_DIR"] = tempfile.mkdtemp()
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class _Meta(type):
    def __getattr__(cls, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return Stub()


class Stub(metaclass=_Meta):
    def __init__(self, *a, **k): pass
    def __call__(self, *a, **k): return Stub()
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return Stub()
    def __or__(self, o): return self
    def __ror__(self, o): return self
    def __iter__(self): return iter(())
    def __bool__(self): return True
    def __int__(self): return 0
    def __float__(self): return 0.0
    def __index__(self): return 0


def install_stubs():
    for name in ("PySide6", "PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets"):
        m = types.ModuleType(name)
        m.__getattr__ = lambda attr, _n=name: (lambda *a, **k: Stub()) if attr == "Signal" else type(attr, (Stub,), {})
        sys.modules[name] = m
    sys.modules["PySide6.QtCore"].Signal = lambda *a, **k: Stub()
    sys.modules["PySide6.QtCore"].Qt = Stub()
    for n in ("QObject",):
        setattr(sys.modules["PySide6.QtCore"], n, type(n, (Stub,), {}))


try:
    import PySide6  # noqa: F401
    REAL = True
except Exception:
    REAL = False
    install_stubs()


class UiSmoke(unittest.TestCase):
    def test_main_window_builds(self):
        from jarvis import agent as agent_mod, ui, voice
        from jarvis.memory import Memory

        class FakeCtl:
            hands_free = False

            def __init__(self):
                self.agent = agent_mod.Agent(Memory(Path(tempfile.mkdtemp()) / "u.db"))
                self.tts = voice.TTS(False)
                self.submitted = []

            def submit(self, t): self.submitted.append(t)
            def toggle_mic(self, *a): pass
            def stop(self): pass
            def emergency(self): pass
            def set_hands_free(self, on): pass
            def set_clap(self, on): pass

        if REAL:
            from PySide6.QtWidgets import QApplication
            app = QApplication.instance() or QApplication([])
        bus = ui.Bus()
        w = ui.MainWindow(bus, FakeCtl())
        self.assertIsNotNone(w)

    def test_pages_build_and_actions_run(self):
        from jarvis import agent as agent_mod, pages
        from jarvis.memory import Memory
        mem = Memory(Path(tempfile.mkdtemp()) / "p.db")

        class FakeCtl:
            def __init__(self):
                self.agent = agent_mod.Agent(mem)
                self.sent = []
            def submit(self, t): self.sent.append(t)
            def emergency(self): self.sent.append("EMERGENCY")

        if REAL:
            from PySide6.QtWidgets import QApplication
            QApplication.instance() or QApplication([])
        ctl = FakeCtl()
        built = pages.build_pages(ctl, mem)
        self.assertEqual([b[0] for b in built][:3], ["◎ Missions", "☰ Agents", "📚 Knowledge"])
        # the action helpers themselves are plain functions: exercise them
        self.assertTrue(pages.T("get_time")({})["ok"])
        self.assertFalse(pages.T("kb_remove", source="path")({"path": "does-not-exist"})["ok"])
        self.assertTrue(pages.T("list_missions")({})["ok"])


if __name__ == "__main__":
    unittest.main()
