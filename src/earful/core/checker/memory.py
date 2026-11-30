"""What a model context holds of the run, read by id: the user's speeches, and what was said
in each assistant message."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .records import plain

Item = dict[str, Any]


@dataclass
class Holds:
    """The speeches and the things said that one context's items hold, by item index."""

    speeches: list[tuple[int, int]] = field(default_factory=list)  # (item, speech), in order
    stray: list[int] = field(default_factory=list)  # user items with text and no speech
    said: dict[str, list[tuple[int, str]]] = field(default_factory=dict)  # key -> (item, text)
    unsaid: list[int] = field(default_factory=list)  # assistant items with text outside their parts

    @property
    def present(self) -> set[int]:
        return {speech for _item, speech in self.speeches}

    def item_of(self, speech: int) -> int | None:
        """The first item that holds ``speech``: where its turn begins."""
        return next((item for item, s in self.speeches if s == speech), None)

    def last_item_of(self, speech: int) -> int | None:
        """The last item that holds ``speech``: where its turn ends."""
        return next((item for item, s in reversed(self.speeches) if s == speech), None)

    def first(self, key: str) -> int | None:
        found = self.said.get(key)
        return found[0][0] if found else None

    def remembered(self, key: str) -> str:
        """The text of every part of ``key`` the context holds, in order, joined."""
        return " ".join(text for _item, text in self.said.get(key, ()))


def key_of(part: dict[str, Any]) -> str:
    return f"reply {part['call']}" if part["call"] is not None else f"utterance {part['utterance']}"


def has_uncovered_text(text: str, parts: list[dict[str, Any]]) -> bool:
    """Whether any non-whitespace falls outside the ordered spans."""
    end = 0
    for part in parts:
        if text[end : part["from"]].strip():
            return True
        end = part["to"]
    return bool(text[end:].strip())


def holds(items: list[Item]) -> Holds:
    out = Holds()
    for index, item in enumerate(items):
        if item["type"] != "message":
            continue
        text = item.get("text") or ""
        if item.get("role") == "user":
            speeches = item.get("speeches", [])
            out.speeches += [(index, speech) for speech in speeches]
            if not speeches and plain(text):
                out.stray.append(index)
        elif item.get("role") == "assistant":
            parts = item.get("parts", [])
            for part in parts:
                said = text[part["from"] : part["to"]]
                out.said.setdefault(key_of(part), []).append((index, said))
            if has_uncovered_text(text, parts):
                out.unsaid.append(index)
    return out


__all__ = ["Holds", "Item", "has_uncovered_text", "holds", "key_of"]
