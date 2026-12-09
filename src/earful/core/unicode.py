"""Unicode text classification shared by the core, validators and scripted parties."""

from __future__ import annotations

from .unicode_alnum import is_alnum


def has_transcript(text: str | None) -> bool:
    """Whether ``text`` carries spoken content: at least one Unicode letter or digit.

    Whitespace, zero-width spaces and bare punctuation do not count as a transcript.
    """
    if not text:
        return False
    return any(is_alnum(ch) for ch in text)


__all__ = ["has_transcript"]
