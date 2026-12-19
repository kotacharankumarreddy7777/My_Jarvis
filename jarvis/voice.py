"""Voice: microphone recording with silence detection, Groq Whisper speech-to-text (English + Telugu),
and streaming text-to-speech with Microsoft neural voices (edge-tts). TTS starts on the first sentence."""
from __future__ import annotations

import asyncio
import difflib
import io
import logging
import os
import queue
import re
import threading
import time
import wave
from collections import deque

from . import config
from .fastpath import lang_of

log = logging.getLogger("jarvis.voice")


class VoiceError(Exception):
    pass


# ---------------------------------------------------------------- text helpers

_EMOJI = re.compile("[\U00010000-\U0010ffff\u2600-\u27bf\u2b00-\u2bff]", re.UNICODE)


def clean_for_tts(text: str) -> str:
    t = re.sub(r"https?://\S+", " link ", text)
    t = re.sub(r"[*_`#>~|]+", " ", t)
    t = _EMOJI.sub("", t)
    return re.sub(r"\s+", " ", t).strip()


class SentenceBuffer:
    """Cuts streamed text into sentences so speech can start before the model has finished."""
    END = re.compile(r"[.!?।]+[\"')\]]?\s|\n")

    def __init__(self, first_min: int = 6, min_len: int = 24):
        self.buf, self.pending, self.first_min, self.min_len, self.sent_any = "", "", first_min, min_len, False

    def feed(self, piece: str) -> list[str]:
        self.buf += piece
        out: list[str] = []
        while True:
            m = self.END.search(self.buf)
            if not m:
                break
            sentence, self.buf = self.buf[:m.end()], self.buf[m.end():]
            self.pending = (self.pending + " " + sentence).strip()
            need = self.first_min if not self.sent_any else self.min_len
            if len(self.pending) >= need:
                out.append(self.pending)
                self.pending, self.sent_any = "", True
        return out

    def flush(self) -> list[str]:
        rest = (self.pending + " " + self.buf).strip()
        self.pending = self.buf = ""
        return [rest] if rest else []


# ---------------------------------------------------------------- wake word

def strip_wake_word(text: str) -> tuple[bool, str]:
    """Return (heard_wake_word, rest_of_sentence). Tolerates Whisper's spelling variants."""
    words = text.strip().split()
    variants = {config.WAKE_WORD, "జార్విస్", "జార్వీస్", "జార్విస్"}
    for i in range(min(2, len(words))):
        w = re.sub(r"[^\w\u0c00-\u0c7f]", "", words[i].lower())
        if w and any(difflib.SequenceMatcher(None, w, v).ratio() >= 0.72 for v in variants):
            return True, " ".join(words[i + 1:]).lstrip(",:- ")
    return False, text.strip()


# ---------------------------------------------------------------- recording

class Recorder:
    RATE, BLOCK = 16000, 480  # 30 ms blocks

    def record(self, stop_evt: threading.Event, max_s: float = 20.0, silence_s: float = 0.9,
               wait_s: float | None = 7.0, on_level=None) -> bytes | None:
        """Record one utterance. Returns WAV bytes, or None if nobody spoke."""
        try:
            import numpy as np
            import sounddevice as sd
        except Exception as e:
            raise VoiceError(f"Audio libraries missing ({e}). Run: pip install sounddevice numpy")
        q: "queue.Queue[bytes]" = queue.Queue()
        try:
            stream = sd.RawInputStream(samplerate=self.RATE, blocksize=self.BLOCK, channels=1, dtype="int16",
                                       callback=lambda indata, f, t, s: q.put(bytes(indata)))
            stream.start()
        except Exception as e:
            raise VoiceError(f"Cannot open the microphone: {e}")
        frames: list[bytes] = []
        preroll: deque[bytes] = deque(maxlen=10)
        noise, calib, started, last_voice, loud = [], 10, False, 0.0, 0
        t0 = time.time()
        try:
            while not stop_evt.is_set():
                try:
                    blk = q.get(timeout=0.2)
                except queue.Empty:
                    continue
                rms = float(np.sqrt(np.mean(np.frombuffer(blk, dtype=np.int16).astype(np.float32) ** 2)))
                if on_level:
                    on_level(min(1.0, rms / 4000))
                if len(noise) < calib:
                    noise.append(rms)
                    preroll.append(blk)
                    continue
                thr = max(350.0, (sum(noise) / len(noise)) * 3.0)
                now = time.time()
                if not started:
                    preroll.append(blk)
                    loud = loud + 1 if rms > thr else 0
                    if loud >= 3:
                        started, last_voice = True, now
                        frames.extend(preroll)
                    elif wait_s is not None and now - t0 > wait_s:
                        return None
                else:
                    frames.append(blk)
                    if rms > thr:
                        last_voice = now
                    if now - last_voice > silence_s or now - t0 > max_s:
                        break
        finally:
            stream.stop()
            stream.close()
        if not started and not frames:
            return None
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.RATE)
            w.writeframes(b"".join(frames))
        return buf.getvalue()


HALLUCINATIONS = {"you", "thank you", "thanks", "thanks for watching", "bye", "okay", "ok", "uh", "um", "hmm"}


def transcribe(wav: bytes) -> str:
    from . import llm
    p = config.PROVIDERS["groq"]
    if not p.key:
        raise VoiceError("Voice input needs GROQ_API_KEY in the .env file (Groq Whisper does the listening).")
    data = {"model": config.STT_MODEL, "response_format": "json", "temperature": "0"}
    if config.STT_LANGUAGE:
        data["language"] = config.STT_LANGUAGE
    r = llm.client().post(p.base + "/audio/transcriptions", headers={"Authorization": f"Bearer {p.key}"},
                          files={"file": ("speech.wav", wav, "audio/wav")}, data=data, timeout=25)
    if r.status_code != 200:
        raise VoiceError(f"Speech recognition failed (HTTP {r.status_code}): {r.text[:150]}")
    text = (r.json().get("text") or "").strip()
    if text.lower().strip(" .!?") in HALLUCINATIONS:
        return ""
    return text


# ---------------------------------------------------------------- speaking

class TTS:
    """Two background threads: one synthesises the next sentence while the other plays the current one."""

    def __init__(self, enabled: bool = True, on_error=None):
        self.enabled = enabled
        self.on_error = on_error or (lambda m: None)
        self._gen = 0
        self._text_q: "queue.Queue[tuple]" = queue.Queue()
        self._audio_q: "queue.Queue[tuple]" = queue.Queue(maxsize=3)
        self._playing = False
        self._pg = None
        self._warned = False
        threading.Thread(target=self._synth_loop, daemon=True, name="tts-synth").start()
        threading.Thread(target=self._play_loop, daemon=True, name="tts-play").start()

    def say(self, text: str, lang: str | None = None) -> None:
        text = clean_for_tts(text)
        if self.enabled and text:
            self._text_q.put((self._gen, text, lang or lang_of(text)))

    def stop(self) -> None:
        self._gen += 1
        for q in (self._text_q, self._audio_q):
            try:
                while True:
                    q.get_nowait()
            except queue.Empty:
                pass
        if self._pg:
            try:
                self._pg.mixer.music.stop()
            except Exception:
                pass

    def busy(self) -> bool:
        return self._playing or not self._text_q.empty() or not self._audio_q.empty()

    def _voice(self, lang: str) -> str:
        return config.TTS_VOICE_TE if lang == "te" else config.TTS_VOICE_EN

    def _synth_loop(self) -> None:
        loop = asyncio.new_event_loop()

        async def synth(text, voice):
            import edge_tts
            buf = bytearray()
            async for ch in edge_tts.Communicate(text, voice, rate=config.TTS_RATE).stream():
                if ch["type"] == "audio":
                    buf += ch["data"]
            return bytes(buf)

        while True:
            gen, text, lang = self._text_q.get()
            if gen != self._gen:
                continue
            audio = b""
            for attempt in range(2):
                try:
                    audio = loop.run_until_complete(synth(text, self._voice(lang)))
                    break
                except Exception as e:
                    log.warning("TTS synth failed: %s", e)
                    if attempt == 1 and not self._warned:
                        self._warned = True
                        self.on_error(f"Speech output failed ({type(e).__name__}). Is edge-tts installed and are you online?")
            if audio and gen == self._gen:
                self._audio_q.put((gen, audio))

    def _play_loop(self) -> None:
        while True:
            gen, audio = self._audio_q.get()
            if gen != self._gen:
                continue
            try:
                if self._pg is None:
                    os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
                    import pygame
                    pygame.mixer.init()
                    self._pg = pygame
                self._playing = True
                self._pg.mixer.music.load(io.BytesIO(audio), "mp3")
                self._pg.mixer.music.play()
                while self._pg.mixer.music.get_busy() and gen == self._gen:
                    time.sleep(0.02)
            except Exception as e:
                log.warning("TTS playback failed: %s", e)
                if not self._warned:
                    self._warned = True
                    self.on_error(f"Cannot play audio ({type(e).__name__}: {e}). Is pygame installed?")
            finally:
                self._playing = False
