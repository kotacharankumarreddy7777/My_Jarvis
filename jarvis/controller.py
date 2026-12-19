"""Glue between UI, voice and agent. All heavy work happens on background threads."""
from __future__ import annotations

import logging
import queue
import threading
import time

from . import clap, config, llm, tools, voice
from .agent import Agent, Scheduler
from .voice import Recorder, SentenceBuffer, TTS, VoiceError

log = logging.getLogger("jarvis.controller")


class Controller:
    def __init__(self, bus, agent: Agent, tts: TTS):
        self.bus, self.agent, self.tts = bus, agent, tts
        self.rec = Recorder()
        self.cancel = threading.Event()
        self.rec_stop = threading.Event()
        self._hf_stop = threading.Event()
        self._q: "queue.Queue[tuple[str, threading.Event]]" = queue.Queue()
        self.busy = False
        self.recording = False
        self.hands_free = False
        self.last_interaction = 0.0
        self._hf_thread: threading.Thread | None = None
        self._clap: clap.ClapListener | None = None
        self._approval_lock = threading.Lock()
        threading.Thread(target=self._worker, daemon=True, name="agent-worker").start()
        self.scheduler = Scheduler(agent.mem, lambda text: self.on_tool_event("reminder", text))
        self.scheduler.start()
        if config.CLAP_ON_START:
            self.set_clap(True)

    # ---------------- text commands
    def submit(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        self.tts.stop()                      # barge-in: stop talking the moment a new command arrives
        tools.EMERGENCY.clear()              # a new command lifts an emergency stop
        evt = threading.Event()
        self.cancel.set()                    # abort whatever was running
        self.cancel = evt
        self._q.put((text, evt))

    def emergency(self) -> None:
        """Hard stop: cancel the running command, stop speech and recording, and make every tool refuse until the next command."""
        tools.EMERGENCY.set()
        self.stop()
        self.bus.notice.emit("EMERGENCY STOP: nothing will run until you give a new command.")

    def stop(self) -> None:
        self.cancel.set()
        self.rec_stop.set()
        self.tts.stop()
        self.bus.status.emit("idle")

    def _worker(self) -> None:
        while True:
            text, cancel = self._q.get()
            if cancel.is_set():              # superseded by a newer command
                continue
            self._process(text, cancel)

    def _process(self, text: str, cancel: threading.Event) -> None:
        self.busy = True
        t0 = time.time()
        self.bus.user.emit(text)
        self.bus.status.emit("thinking")
        sb = SentenceBuffer()

        def on_text(piece: str) -> None:
            if cancel.is_set():
                return
            self.bus.text.emit(piece)
            for s in sb.feed(piece):
                self.tts.say(s)

        try:
            self.agent.respond(text, cancel, on_text, lambda s: self.bus.status.emit(s), stop_speech=self.tts.stop)
        except llm.AllProvidersFailed as e:
            self.bus.error.emit(str(e))
            self.tts.say("I can't reach any AI service right now.", "en")
        except Exception as e:
            log.exception("command failed")
            self.bus.error.emit(f"Something went wrong: {type(e).__name__}: {e}")
        finally:
            if not cancel.is_set():
                for s in sb.flush():
                    self.tts.say(s)
            log.info("command handled in %.2fs: %r", time.time() - t0, text[:60])
            self.busy = False
            self.last_interaction = time.time()
            self.bus.end.emit()
            self.bus.status.emit("idle")

    # ---------------- microphone
    def toggle_mic(self) -> None:
        if self.recording:
            self.rec_stop.set()
            return
        threading.Thread(target=self._listen_once, daemon=True, name="mic").start()

    def _listen_once(self) -> None:
        self.recording = True
        self.rec_stop = threading.Event()
        self.tts.stop()
        self.bus.status.emit("listening")
        try:
            wav = self.rec.record(self.rec_stop, on_level=self.bus.level.emit)
            if not wav:
                self.bus.notice.emit("I didn't hear anything.")
                return
            self.bus.status.emit("transcribing")
            text = voice.transcribe(wav)
            if text:
                self.submit(text)
            else:
                self.bus.notice.emit("I couldn't make out any words.")
        except VoiceError as e:
            self.bus.error.emit(str(e))
        except Exception as e:
            log.exception("listen failed")
            self.bus.error.emit(f"Listening failed: {e}")
        finally:
            self.recording = False
            if not self.busy:
                self.bus.status.emit("idle")

    def set_hands_free(self, on: bool) -> None:
        self.hands_free = on
        self._hf_stop.set()
        if on:
            self._hf_stop = threading.Event()
            self._hf_thread = threading.Thread(target=self._hf_loop, args=(self._hf_stop,), daemon=True, name="handsfree")
            self._hf_thread.start()
            self.bus.notice.emit(f"Hands-free is ON. Say '{config.WAKE_WORD.title()}' before a command. "
                                 "The microphone is live and speech is sent to Groq for recognition.")
        else:
            self.bus.notice.emit("Hands-free is OFF.")
            self.bus.status.emit("idle")

    def _hf_loop(self, stop: threading.Event) -> None:
        while not stop.is_set():
            if self.tts.busy() or self.recording or self.busy:
                time.sleep(0.15)
                continue
            try:
                self.bus.status.emit("hands-free")
                wav = self.rec.record(stop, wait_s=None, silence_s=0.8, on_level=self.bus.level.emit)
                if not wav or stop.is_set():
                    continue
                text = voice.transcribe(wav)
                if not text:
                    continue
                heard, rest = voice.strip_wake_word(text)
                if heard and rest:
                    self.submit(rest)
                elif heard:
                    self.last_interaction = time.time()
                    self.tts.say("Yes?", "en")
                elif time.time() - self.last_interaction < 12:   # follow-up without repeating the wake word
                    self.submit(text)
            except VoiceError as e:
                self.bus.error.emit(str(e))
                self.hands_free = False
                self.bus.notice.emit("Hands-free turned off because of the error above.")
                return
            except Exception:
                log.exception("hands-free loop")
                time.sleep(1)

    def set_clap(self, on: bool) -> None:
        if on and not self._clap:
            self._clap = clap.ClapListener(lambda: self.bus.toggle_mic.emit(), lambda m: self.bus.error.emit(m))
            self._clap.start()
            self.bus.notice.emit("Clap activation is ON: clap twice to start listening. The microphone is analysing loudness only (nothing is recorded or sent).")
        elif not on and self._clap:
            self._clap.stop()
            self._clap = None
            self.bus.notice.emit("Clap activation is OFF.")

    # ---------------- hooks used by tools
    def approver(self, title: str, detail: str) -> bool:
        with self._approval_lock:            # several agents may ask at once: show one dialog at a time
            req = {"title": title, "detail": detail, "event": threading.Event(), "result": False}
            self.bus.status.emit("waiting for your approval")
            self.bus.approval.emit(req)
            req["event"].wait(90)
            return bool(req["result"])

    def on_tool_event(self, kind: str, msg: str) -> None:
        if kind == "reminder":
            self.bus.notice.emit(f"Reminder: {msg}")
            self.tts.say(f"Reminder: {msg}")
        elif kind == "status":
            self.bus.status.emit(msg)

    def shutdown(self) -> None:
        self.scheduler.stop()
        self.set_clap(False)
        self.cancel.set()
        self._hf_stop.set()
        self.rec_stop.set()
        self.tts.stop()
