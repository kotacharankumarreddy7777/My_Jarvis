"""Clap activation: a double clap wakes JARVIS (starts listening). Lightweight: only measures loudness of 30 ms blocks.

A clap is a SHORT loud burst that rises sharply above the background noise; speech, music and door slams are rejected by
duration and rise-time checks. Calibration adapts to the room. Not perfect: tune `ratio` if it triggers too often or never."""
from __future__ import annotations

import threading
import time


class ClapDetector:
    def __init__(self, pattern: int = 2, ratio: float = 6.0, abs_min: float = 1500.0, max_len: float = 0.20,
                 gap_min: float = 0.12, gap_max: float = 0.80, cooldown: float = 2.0):
        self.pattern, self.ratio, self.abs_min = pattern, ratio, abs_min
        self.max_len, self.gap_min, self.gap_max, self.cooldown = max_len, gap_min, gap_max, cooldown
        self.noise = 200.0
        self.in_burst, self.burst_start, self.claps = False, 0.0, []
        self.last_fire = -99.0
        self.false_rejects = 0           # bursts rejected as too long (speech/music): shown in diagnostics

    def threshold(self) -> float:
        return max(self.abs_min, self.noise * self.ratio)

    def feed(self, rms: float, now: float) -> bool:
        """Feed one block's RMS. Returns True when the clap pattern is detected."""
        thr = self.threshold()
        if not self.in_burst:
            if rms > thr:
                self.in_burst, self.burst_start = True, now
            else:
                self.noise = 0.98 * self.noise + 0.02 * rms          # adapt only while quiet
            return False
        if rms > thr * 0.5:                                           # burst still going
            if now - self.burst_start > self.max_len:
                self.in_burst = False                                 # too long: speech, music, a slam
                self.false_rejects += 1
                self.claps.clear()
            return False
        self.in_burst = False                                         # burst ended: short enough to be a clap
        self.claps = [t for t in self.claps if now - t <= self.gap_max * self.pattern]
        if self.claps and self.burst_start - self.claps[-1] < self.gap_min:
            return False                                              # an echo of the previous clap
        self.claps.append(self.burst_start)
        if len(self.claps) >= self.pattern and now - self.last_fire > self.cooldown:
            gaps = [b - a for a, b in zip(self.claps, self.claps[1:])]
            if all(self.gap_min <= g <= self.gap_max for g in gaps[-(self.pattern - 1):]):
                self.last_fire, self.claps = now, []
                return True
        return False


class ClapListener(threading.Thread):
    """Runs the detector on the microphone. The red MIC LIVE indicator is shown by the UI while this runs."""

    def __init__(self, on_clap, on_error, pattern: int = 2):
        super().__init__(daemon=True, name="clap")
        self.on_clap, self.on_error, self.det = on_clap, on_error, ClapDetector(pattern)
        self._stop_evt = threading.Event()

    def stop(self) -> None:
        self._stop_evt.set()

    def run(self) -> None:
        try:
            import numpy as np
            import sounddevice as sd
        except Exception as e:
            self.on_error(f"Clap activation needs sounddevice and numpy ({e})")
            return
        try:
            with sd.InputStream(samplerate=16000, blocksize=480, channels=1, dtype="int16") as stream:
                while not self._stop_evt.is_set():
                    data, _ = stream.read(480)
                    rms = float(np.sqrt(np.mean(data.astype(np.float32) ** 2)))
                    if self.det.feed(rms, time.time()):
                        self.on_clap()
        except Exception as e:
            self.on_error(f"Clap activation stopped: {e}")
