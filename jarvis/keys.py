"""API-key storage. Keys live in Windows Credential Manager (via `keyring`), never in the repo.
A .env file or real environment variables still work and take priority (handy for development)."""
from __future__ import annotations

SERVICE = "JARVIS"


def _kr():
    try:
        import keyring
        return keyring
    except Exception:
        return None


def get(name: str) -> str:
    kr = _kr()
    if not kr:
        return ""
    try:
        return (kr.get_password(SERVICE, name) or "").strip()
    except Exception:
        return ""


def save(name: str, value: str) -> bool:
    kr = _kr()
    if not kr:
        return False
    try:
        if value.strip():
            kr.set_password(SERVICE, name, value.strip())
        else:
            try:
                kr.delete_password(SERVICE, name)
            except Exception:
                pass
        return True
    except Exception:
        return False
