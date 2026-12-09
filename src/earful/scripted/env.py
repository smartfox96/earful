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


class VirtualEnv:
    """Context manager supplying dummy provider API keys where ``os.environ`` has none or an
    empty one. On exit each variable is as it was, absent or empty."""

    def __init__(self, extra: dict[str, str] | None = None) -> None:
        self._defaults = {**VIRTUAL_ENV_DEFAULTS, **(extra or {})}
        self._patches = Patches()

    def __enter__(self) -> None:
        self._patches = Patches()
        for key, value in self._defaults.items():
            if not os.environ.get(key):
                self._patches.setitem(os.environ, key, value)

    def __exit__(self, *_exc: object) -> None:
        self._patches.undo()


__all__ = ["VIRTUAL_ENV_DEFAULTS", "VirtualEnv"]
