"""Deterministic dummy provider API keys for offline execution inside virtual containers."""

from __future__ import annotations

import os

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
    """Context manager supplying dummy provider API keys only when absent from ``os.environ``."""

    def __init__(self, extra: dict[str, str] | None = None) -> None:
        self._defaults = {**VIRTUAL_ENV_DEFAULTS, **(extra or {})}
        self._added: list[str] = []

    def __enter__(self) -> None:
        for key, value in self._defaults.items():
            if not os.environ.get(key):
                os.environ[key] = value
                self._added.append(key)

    def __exit__(self, *_exc: object) -> None:
        for key in self._added:
            os.environ.pop(key, None)
        self._added.clear()


__all__ = ["VIRTUAL_ENV_DEFAULTS", "VirtualEnv"]
