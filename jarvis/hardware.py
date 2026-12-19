"""Hardware tier detection: decides concurrency and animation quality so weak laptops stay usable."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass
class Profile:
    tier: str
    cpus: int
    ram_gb: float
    max_parallel_agents: int
    fps: int
    reduce_motion: bool


def detect() -> Profile:
    cpus = os.cpu_count() or 2
    try:
        import psutil
        ram = psutil.virtual_memory().total / 2**30
    except Exception:
        ram = 8.0
    if ram < 7.5 or cpus <= 2:
        return Profile("basic", cpus, round(ram, 1), 1, 15, True)
    if ram < 15 or cpus <= 4:
        return Profile("standard", cpus, round(ram, 1), 2, 30, False)
    return Profile("performance", cpus, round(ram, 1), 4, 40, False)


PROFILE = detect()
