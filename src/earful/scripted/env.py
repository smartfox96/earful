"""Deterministic dummy provider API keys for offline execution inside virtual containers."""

from __future__ import annotations

import os

from .patches import Patches

VIRTUAL_ENV_DEFAULTS: dict[str, str] = {
    "LIVEKIT_API_KEY": "earful-virtual-livekit-api-key",
    "LIVEKIT_API_SECRET": "earful-virtual-livekit-api-secret-key-000000",
    "LIVEKIT_URL": "wss://virtual.earful.local",
    "OPENAI_API_KEY": "sk-earful-virtual",
    "DEEPGRAM_API_KEY": "dg-earful-virtual",
    "CARTESIA_API_KEY": "ct-earful-virtual",
    "ELEVENLABS_API_KEY": "el-earful-virtual",
    "ELEVEN_API_KEY": "el-earful-virtual",
    "GOOGLE_API_KEY": "gg-earful-virtual",
    "GEMINI_API_KEY": "gg-earful-virtual",
    "ANTHROPIC_API_KEY": "an-earful-virtual",
    "GROQ_API_KEY": "gq-earful-virtual",
    "ASSEMBLYAI_API_KEY": "aa-earful-virtual",
    "DAILY_API_KEY": "dl-earful-virtual",
    "DAILY_SAMPLE_ROOM_URL": "https://virtual.earful.local/room",
}
PROXY_ENV_KEYS: tuple[str, ...] = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)


class VirtualEnv:
    """Context manager supplying dummy provider API keys where ``os.environ`` has none or an
    empty one, and scrubbing host HTTP proxy variables for offline virtual runs."""

    def __init__(self, extra: dict[str, str] | None = None) -> None:
        self._extra = dict(extra or {})
        self._defaults = {**VIRTUAL_ENV_DEFAULTS, **self._extra}
        self._patches = Patches()

    def __enter__(self) -> None:
        self._patches = Patches()
        for key, value in self._defaults.items():
            self._patches.setitem(os.environ, key, value)
        for key in PROXY_ENV_KEYS:
            if key not in self._extra:
                self._patches.delitem(os.environ, key)

    def __exit__(self, *_exc: object) -> None:
        self._patches.undo()


__all__ = ["PROXY_ENV_KEYS", "VIRTUAL_ENV_DEFAULTS", "VirtualEnv"]
