from __future__ import annotations

import sys

from . import config, llm, tools
from .agent import Agent
from .memory import Memory


def run_gui() -> int:
    log = config.setup_logging()
    from PySide6.QtCore import QLockFile
    from PySide6.QtWidgets import QApplication, QMessageBox
    from .controller import Controller
    from .ui import Bus, MainWindow
    from .voice import TTS

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    lock = QLockFile(str(config.DATA_DIR / "jarvis.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(200):
        QMessageBox.information(None, "JARVIS", "JARVIS is already running (check the system tray).")
        return 0

    bus = Bus()
    mem = Memory()
    agent = Agent(mem)
    tts = TTS(config.TTS_ENABLED, on_error=lambda m: bus.error.emit(m))
    ctl = Controller(bus, agent, tts)
    tools.set_approver(ctl.approver)
    tools.on_event = ctl.on_tool_event
    win = MainWindow(bus, ctl)
    from .ui import PetWidget
    pet = PetWidget(lambda: (win.show() if win.isHidden() else win.hide(), pet.hide() if win.isVisible() else pet.show()))
    win.show()
    app.aboutToQuit.connect(ctl.shutdown)

    enabled = llm.enabled_providers()
    if enabled:
        llm.warmup()
        bus.notice.emit(f"Ready, {config.USER_NAME}. Providers: {', '.join(enabled)}. "
                        "Type or press the mic. తెలుగులో కూడా మాట్లాడవచ్చు.")
    else:
        bus.notice.emit("Welcome! JARVIS needs one free API key to think. Click the ⚙ button, paste a key "
                        "(Groq is the quickest: console.groq.com/keys), press Save, and start talking.")
        blocked = [n for n, p in config.PROVIDERS.items() if p.blocked_reason]
        if blocked:
            bus.notice.emit(f"These providers have keys but are blocked by free-only mode: {', '.join(blocked)}.")
    if config.HANDS_FREE_ON_START and enabled:
        win.b_hf.setChecked(True)

    def _update_check():
        from . import updater
        u = updater.check()
        if u:
            bus.update.emit(u)
    import threading
    threading.Thread(target=_update_check, daemon=True).start()

    def _mcp():
        from . import mcp
        rep = mcp.load_all()
        if rep:
            bus.notice.emit('MCP servers: ' + '; '.join(f'{k} {v}' for k, v in rep.items()))
    threading.Thread(target=_mcp, daemon=True).start()
    app.aboutToQuit.connect(lambda: __import__('jarvis.mcp', fromlist=['x']).shutdown())

    try:
        from pynput import keyboard
        hk = keyboard.GlobalHotKeys({config.HOTKEY_MIC: bus.toggle_mic.emit, config.HOTKEY_SHOW: bus.toggle_window.emit,
                                     '<ctrl>+<alt>+<esc>': ctl.emergency})
        hk.daemon = True
        hk.start()
    except Exception as e:
        log.warning("global hotkeys unavailable: %s", e)
        bus.notice.emit("Global hotkeys are unavailable; use the buttons.")
    log.info("JARVIS started with providers %s", enabled)
    return app.exec()


def run_cli() -> int:
    """Text-only mode: no window needed. Useful for testing keys and tools."""
    import threading
    config.setup_logging()
    mem = Memory()
    agent = Agent(mem)
    tools.set_approver(lambda title, detail: input(f"\n[APPROVAL] {title}\n  {detail}\n  Allow? (y/N) ").strip().lower() == "y")
    print("JARVIS text mode. Providers:", ", ".join(llm.enabled_providers()) or "NONE (fill in .env)")
    print("Type a command (Ctrl+C to quit).")
    while True:
        try:
            text = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if text:
            print("jarvis> ", end="", flush=True)
            try:
                agent.respond(text, threading.Event(), lambda d: print(d, end="", flush=True), lambda s: None)
            except Exception as e:
                print(f"\n[error] {e}")
            print()


def run_check() -> int:
    """Diagnostics: python, libraries, providers (live ping), microphone."""
    import importlib
    import time
    print(f"Python {sys.version.split()[0]} on {sys.platform}")
    for mod in ("PySide6", "httpx", "edge_tts", "pygame", "sounddevice", "numpy", "pyautogui", "pygetwindow",
                "pyperclip", "mss", "PIL", "psutil", "send2trash", "screen_brightness_control", "bs4", "ddgs", "pynput"):
        try:
            importlib.import_module(mod)
            print(f"  OK       {mod}")
        except Exception as e:
            print(f"  MISSING  {mod}  ({type(e).__name__})")
    print(f"\nProviders (free-only mode: {'OFF, paid allowed' if config.ALLOW_PAID else 'ON'}):")
    for name, p in config.PROVIDERS.items():
        if not p.enabled:
            print(f"  --       {name}: no key set")
            continue
        if not p.usable:
            print(f"  BLOCKED  {name}: {p.blocked_reason}")
            continue
        t0 = time.time()
        try:
            res = llm.stream_chat(p, [{"role": "user", "content": "Reply with the single word: ready"}], None)
            print(f"  OK       {name} ({p.model}) {time.time() - t0:.2f}s -> {res['content'].strip()[:30]!r}")
        except Exception as e:
            print(f"  FAILED   {name} ({p.model}): {str(e)[:160]}")
    print("\nFree public APIs (from the public-apis list):")
    try:
        from . import freeapis
        for name, ok, err in freeapis.health_check():
            print(f"  {'OK      ' if ok else 'DOWN    '} {name} {err}")
    except Exception as e:
        print("  could not run:", e)
    try:
        import sounddevice as sd
        print("\nMicrophone:", sd.query_devices(kind="input")["name"])
    except Exception as e:
        print("\nMicrophone: not available:", e)
    print("\nData folder:", config.DATA_DIR)
    return 0


def bench_text() -> str:
    """Measured latency: local command routing and time-to-first-token for every usable provider."""
    out: list[str] = []
    print = lambda *a, **k: out.append(" ".join(str(x) for x in a))  # noqa: A001
    import statistics
    import time
    from . import fastpath
    phrases = ["open chrome", "క్రోమ్ ఓపెన్ చేయి", "volume up", "what time is it", "search for python tutorials",
               "explain how a rainbow forms", "వాల్యూమ్ తగ్గించు", "play lofi on youtube"]
    times = []
    for _ in range(300):
        for ph in phrases:
            t0 = time.perf_counter()
            fastpath.match(ph)
            times.append((time.perf_counter() - t0) * 1000)
    times.sort()
    print(f"Local routing: n={len(times)}  p50={statistics.median(times):.3f} ms  p95={times[int(len(times) * .95)]:.3f} ms  "
          f"p99={times[int(len(times) * .99)]:.3f} ms  (this PC, text already available)")
    print("\nProvider time-to-first-token (3 runs each, English):")
    for name, p in config.PROVIDERS.items():
        if not p.usable:
            continue
        ttft = []
        for _ in range(3):
            first = []
            t0 = time.perf_counter()
            try:
                llm.stream_chat(p, [{"role": "user", "content": "Say hello in five words."}], None,
                                lambda t, f=first: f.append(time.perf_counter()) if not f else None)
                if first:
                    ttft.append((first[0] - t0) * 1000)
            except Exception as e:
                print(f"  {name}: failed: {str(e)[:100]}")
                break
        if ttft:
            print(f"  {name:10s} {p.model:42s} first token: min {min(ttft):.0f} ms, median {statistics.median(ttft):.0f} ms  (n={len(ttft)})")
    return "\n".join(out)


def run_bench() -> int:
    print(bench_text())
    return 0
