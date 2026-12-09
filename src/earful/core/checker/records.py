"""The speech, tools and playout read from a ledger."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..context_policy import ContextPolicy
from ..unicode import has_transcript

Event = dict[str, Any]

_CJK_KANA_THAI = (
    r"[\u0E00-\u0E7F\u3040-\u30FF\u31F0-\u31FF\u3400-\u4DBF\u4E00-\u9FFF"
    r"\uF900-\uFAFF\U00020000-\U0002FFFF]"
)
_NO_SPACE_EDGE = re.compile(rf"(?<={_CJK_KANA_THAI}) | (?={_CJK_KANA_THAI})")


@dataclass
class Speech:
    index: int
    start: int  # true start, absolute microseconds
    end: int
    transcript: str
    expects_reply: bool
    backchannel: bool
    retires: tuple[str, ...]
    # The VAD reports speeches closer than its silence window as one segment.
    vad_start: Event | None = None
    vad_end: Event | None = None
    segment_start: int = 0
    segment_end: int = 0
    final: Event | None = None

    @property
    def delivery(self) -> Event:
        if self.final is None:
            raise ValueError(f"speech {self.index} was not delivered")
        return self.final

    @property
    def noise(self) -> bool:
        return not has_transcript(self.transcript)

    @property
    def words(self) -> list[str]:
        return self.transcript.split() if has_transcript(self.transcript) else []


def plain(text: str | None) -> str:
    """A text with its runs of whitespace as single spaces (none beside CJK, kana, or Thai)."""
    collapsed = " ".join((text or "").split())
    return _NO_SPACE_EDGE.sub("", collapsed)


def redact_forms(text: str, policy: ContextPolicy) -> list[str]:
    """The raw form of ``text``, plus its redacted form when ``policy`` changes it."""
    if not policy.redact_patterns:
        return [text]
    redacted = policy.redact(text)
    return [text, redacted] if redacted != text else [text]


def map_redacted_words(
    words: list[str],
    text: str,
    policy: ContextPolicy,
    *,
    cut_short: bool,
) -> tuple[int, int, bool]:
    """Map remembered ``text`` back to original-word coordinates ``(whole, partly, obscured)``.

    ``obscured`` is True when ``cut_short`` is True and redaction erased every distinguishing
    word of the reply so memory cannot tell how much was heard.
    """
    raw = " ".join(words)
    got_plain = plain(text)
    raw_plain = plain(raw)
    if not policy.redact_patterns:
        whole, partly = held_words(words, text)
        return whole, partly, False
    red_plain = plain(policy.redact(raw))
    if red_plain == "" and got_plain == "":
        if cut_short and words:
            return 0, 0, True
        return len(words), 0, False
    if (
        red_plain != ""
        and got_plain == red_plain
        and len(words) > 1
        and all(
            plain(policy.redact(" ".join(words[:k]))) == red_plain for k in range(1, len(words) + 1)
        )
    ):
        if cut_short:
            return 0, 0, True
        return len(words), 0, False
    if raw_plain.startswith(got_plain) and (
        not red_plain.startswith(got_plain) or raw_plain == red_plain
    ):
        whole, partly = held_words(words, text)
        return whole, partly, False
    best_k = 0
    best_prefix = ""
    for k in range(len(words) + 1):
        pref = plain(policy.redact(" ".join(words[:k])))
        if got_plain == pref or (pref and got_plain.startswith(pref + " ")):
            best_k = k
            best_prefix = pref
        elif pref == "" and got_plain == "":
            best_k = k
            best_prefix = ""
    partly = 1 if got_plain != best_prefix else 0
    return best_k, partly, False


def held_words(words: list[str], text: str) -> tuple[int, int]:
    """How many of ``words`` a remembered ``text``, which begins as they do, holds whole, and
    1 if it ends inside the word after them."""
    held, at = 0, 0
    remembered = len(plain(text))
    for idx in range(1, len(words) + 1):
        end = len(plain(" ".join(words[:idx])))
        if remembered < end:
            return held, int(remembered > at)
        held, at = idx, end
    return held, 0


# The fields that tell one context item from another, by type; others compare by type.
_ITEM_KEYS = {
    "message": ("role", "text"),
    "function_call": ("name", "call_id", "arguments"),
    "function_call_output": ("call_id", "output"),
}


def unseeded(
    items: list[dict[str, Any]], seeded: list[dict[str, Any]], *, identify: bool = False
) -> list[dict[str, Any]]:
    """``items`` without the history the agent started with: each item of ``seeded`` in turn
    takes out the first item after the last one taken that is the same. One that is no longer
    there takes nothing out."""

    def key(item: dict[str, Any]) -> tuple[Any, ...]:
        return (item["type"], *(item.get(k) for k in _ITEM_KEYS.get(item["type"], ())))

    out, at = list(items), 0
    for item in seeded:
        found = next(
            (
                i
                for i in range(at, len(out))
                if key(out[i]) == key(item)
                and (
                    out[i].get("id") == item["id"]
                    if item.get("id")
                    else not out[i].get("speeches") and not out[i].get("parts")
                )
            ),
            None,
        )
        if found is not None:
            if identify and out[found].get("id"):
                item["id"] = out[found]["id"]
            del out[found]
            at = found
    return out


@dataclass
class ModelCall:
    call: int
    request: Event
    response: Event | None = None
    seeded: list[dict[str, Any]] = field(default_factory=list)

    @property
    def answer(self) -> Event:
        if self.response is None:
            raise ValueError(f"model call {self.call} was not answered")
        return self.response

    @property
    def items(self) -> list[dict[str, Any]]:
        """The context, without the history the agent started with."""
        return unseeded(self.request["data"]["items"], self.seeded)

    @property
    def words(self) -> list[str]:
        return self.response["data"]["text"].split() if self.response else []

    @property
    def tool_calls(self) -> list[dict[str, Any]]:
        return self.response["data"]["tool_calls"] if self.response else []


@dataclass
class Utterance:
    utterance: int
    event: Event
    call: int | None
    part: int
    words: list[str]
    stamps: list[int]

    @property
    def audio_us(self) -> int:
        d = self.event["data"]
        return -(-sum(d["word_samples"]) * 1_000_000 // d["sample_rate"])


@dataclass
class Spoken:
    """Something the agent was scripted to say: a model reply, or text the application spoke."""

    key: str  # "reply 3" or "utterance 5"
    instance: dict[str, int]
    words: list[str]
    born: Event  # llm.response, or tts.synthesized for text the application spoke
    call: int | None
    parts: list[Utterance] = field(default_factory=list)  # what the voice spoke of it, in order

    @property
    def text(self) -> str:
        return " ".join(self.words)

    @property
    def stamps(self) -> list[int]:
        return [stamp for part in self.parts for stamp in part.stamps]

    @property
    def word_samples(self) -> list[int]:
        return [n for part in self.parts for n in part.event["data"]["word_samples"]]


@dataclass
class Segment:
    number: int
    started: Event | None = None
    pauses: list[tuple[Event, Event | None]] = field(default_factory=list)  # (paused, resumed)
    finished: Event | None = None

    def gaps(self) -> list[tuple[Event, Event | None]]:
        """The pauses that silenced it: one that ended the instant it began did not."""
        return [(p, r) for p, r in self.pauses if r is None or r["t_us"] != p["t_us"]]

    def audible(self, until: int) -> list[tuple[int, int]]:
        """Intervals in which the segment was audible; one still open is closed at ``until``."""
        if self.started is None:
            return []
        out, opened = [], self.started["t_us"]
        for paused, resumed in self.gaps():
            out.append((opened, paused["t_us"]))
            if resumed is None:
                return out
            opened = resumed["t_us"]
        out.append((opened, self.finished["t_us"] if self.finished else until))
        return out


@dataclass
class ToolInvocation:
    tool: int
    name: str
    call_id: str | None
    called: Event
    outcome: Event | None = None


@dataclass
class Effect:
    request: int
    intent: str
    requested: Event
    outcome: Event | None = None
    timed_out: Event | None = None  # the caller stopped waiting; the write may still commit

    @property
    def committed(self) -> Event | None:
        return self.outcome if self.outcome and self.outcome["kind"] == "effect.committed" else None


@dataclass
class Playout:
    """What the sink did with one thing the agent was scripted to say."""

    key: str
    parts: list[Utterance]
    interrupted: bool = False
    segments: list[Segment] = field(default_factory=list)
    settled: Event | None = None  # the event after which nothing more of it can play
    pending: bool = False  # the run ended while its audio may still have been in the sink
    played: int = 0  # words whose last sample was consumed
    cut: int = 0  # 1 if playout stopped inside one of its words
    completed_us: dict[int, int] = field(default_factory=dict)  # word index -> completion time
    word_segment: dict[int, Segment] = field(default_factory=dict)  # word index -> segment
    first_audible_us: int | None = None
    first_started_us: int | None = None
    outlasted_hangup: bool = False

    @property
    def events(self) -> list[Event]:
        return [part.event for part in self.parts]

    @property
    def unknown(self) -> tuple[str, str] | None:
        """The code and why what was played of it cannot be told, if it cannot."""
        return ("run-ended", "the run ended before its playout finished") if self.pending else None
