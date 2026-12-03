"""In-memory API keys for the current ComfyUI process.

Keys entered in the node UI live here only. They are never written to
config.json, workflows, PNG metadata, logs, or the model cache, and they are
gone when the ComfyUI process exits.
"""

from __future__ import annotations

import threading

_lock = threading.Lock()
_keys: dict[str, str] = {}


def set_session_key(provider_name: str, api_key: str) -> None:
    """Store or replace the key for a provider. An empty key clears it."""
    name = str(provider_name or "").strip()
    if not name:
        raise ValueError("A provider name is required for a session key.")
    key = str(api_key or "").strip()
    with _lock:
        if key:
            _keys[name] = key
        else:
            _keys.pop(name, None)


def get_session_key(provider_name: str) -> str:
    name = str(provider_name or "").strip()
    if not name:
        return ""
    with _lock:
        return _keys.get(name, "")


def has_session_key(provider_name: str) -> bool:
    return bool(get_session_key(provider_name))


def clear_session_key(provider_name: str) -> None:
    set_session_key(provider_name, "")


def clear_all_session_keys() -> None:
    """Clear every in-memory key. Intended for tests and shutdown cleanup."""
    with _lock:
        _keys.clear()
