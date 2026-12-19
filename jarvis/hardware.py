"""Hardware tier detection: decides concurrency and animation quality so weak laptops stay usable.

Detects CPU, RAM, GPU, OS architecture, available storage and (optionally) network reachability.
Derives a hardware tier (basic / standard / performance) with per-tier concurrency, animation
fps and reduced-motion settings. No dedicated GPU is required; basic laptops remain usable.
"""
from __future__ import annotations

import os
import platform
import shutil
import socket
from dataclasses import dataclass, field


@dataclass
class Profile:
    tier: str
    cpus: int
    ram_gb: float
    max_parallel_agents: int
    fps: int
    reduce_motion: bool
    gpu: str = "unknown"            # "unknown" | "integrated" | "discrete" | "none"
    os_arch: str = "unknown"
    disk_free_gb: float = 0.0
    network: bool = False           # True if a reachable host was contacted


def _gpu_tier() -> str:
    """Best-effort GPU class detection on Windows. Never fails hard."""
    try:
        import wmi  # type: ignore
        c = wmi.WMI()
        for gpu in c.Win32_VideoController():
            name = (gpu.Name or "").lower()
            if any(x in name for x in ("nvidia", "amd", "radeon", "intel arc", "iris xe max")):
                return "discrete"
            if "intel" in name:
                return "integrated"
    except Exception:
        pass
    # Heuristic: lots of RAM usually means a dGPU is plausible; unknown otherwise.
    try:
        import psutil
        ram = psutil.virtual_memory().total / 2**30
        if ram >= 16:
            return "unknown"
    except Exception:
        pass
    return "unknown"


def _disk_free_gb() -> float:
    try:
        usage = shutil.disk_usage(os.path.expanduser("~"))
        return round(usage.free / 2**30, 1)
    except Exception:
        return 0.0


def _network_ok(host: str = "1.1.1.1", port: int = 53, timeout: float = 2.0) -> bool:
    """Cheap TCP reachability probe; tells us if cloud inference is reachable."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def detect(*, probe_network: bool = True) -> Profile:
    cpus = os.cpu_count() or 2
    try:
        import psutil
        ram = psutil.virtual_memory().total / 2**30
    except Exception:
        ram = 8.0
    gpu = _gpu_tier()
    os_arch = platform.machine().lower() or "unknown"
    disk_free = _disk_free_gb()
    network = _network_ok() if probe_network else False

    if ram < 7.5 or cpus <= 2:
        return Profile("basic", cpus, round(ram, 1), 1, 15, True, gpu, os_arch, disk_free, network)
    if ram < 15 or cpus <= 4:
        return Profile("standard", cpus, round(ram, 1), 2, 30, False, gpu, os_arch, disk_free, network)
    return Profile("performance", cpus, round(ram, 1), 4, 40, False, gpu, os_arch, disk_free, network)


PROFILE = detect()


def tier_limits(tier: str) -> dict:
    """Concurrency and quality limits for a hardware tier (used by agents, UI, reactor)."""
    return {
        "basic": {"max_parallel_agents": 1, "fps": 15, "reduce_motion": True,
                  "image_max_side": 768, "vision_quality": "low", "cache_ttl_s": 300},
        "standard": {"max_parallel_agents": 2, "fps": 30, "reduce_motion": False,
                     "image_max_side": 1024, "vision_quality": "medium", "cache_ttl_s": 600},
        "performance": {"max_parallel_agents": 4, "fps": 40, "reduce_motion": False,
                        "image_max_side": 1280, "vision_quality": "high", "cache_ttl_s": 900},
    }.get(tier, {"max_parallel_agents": 1, "fps": 15, "reduce_motion": True,
                 "image_max_side": 768, "vision_quality": "low", "cache_ttl_s": 300})


def summary() -> dict:
    return {
        "tier": PROFILE.tier,
        "cpus": PROFILE.cpus,
        "ram_gb": PROFILE.ram_gb,
        "gpu": PROFILE.gpu,
        "os_arch": PROFILE.os_arch,
        "disk_free_gb": PROFILE.disk_free_gb,
        "network": PROFILE.network,
        "max_parallel_agents": PROFILE.max_parallel_agents,
        "fps": PROFILE.fps,
        "reduce_motion": PROFILE.reduce_motion,
        "limits": tier_limits(PROFILE.tier),
    }
