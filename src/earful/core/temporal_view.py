"""Ordered trace of ledger events and word completions."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .checker.playing import audio_started_heard, word_heard
from .checker.wording import _unsynthesized_tail, project_word_span, strip_tts_markup

if TYPE_CHECKING:
    from .temporal_trace import Formula

Event = dict[str, Any]


_WORD_EVENT = "__word_played__"


class Trace:
    """Precomputed O(N log N) view of a ledger with exact per-word completion points."""

    def __init__(self, events: Sequence[Event]) -> None:
        raw_events = tuple(events)
        self.agent_states: list[str | None] = []
        self.audible: list[bool] = []
        self.claim_plays: dict[int, set[str]] = {}
        self.word_prefix: dict[int, tuple[str, str]] = {}  # idx -> (prev_prefix, curr_prefix)
        self.heard_starts: set[int] = set()
        self.call_agent: dict[int, str | None] = {}
        self._index_cache: dict[Formula, list[int]] = {}
        hangup_us = next((int(e["t_us"]) for e in raw_events if e["kind"] == "user.hangup"), None)
        self.hangup_us: int | None = hangup_us
        seg_started_us: dict[int, int] = {}

        claims_by_call: dict[int, list[tuple[str, int, int]]] = {}
        reply_text_by_call: dict[int, str] = {}
        stamps_by_call: dict[int, list[tuple[int, list[int], list[str]]]] = {}
        stamp_to_word: dict[int, str] = {}
        stamp_to_reply: dict[int, str] = {}
        for e in raw_events:
            kind, data = e["kind"], e["data"]
            if kind == "llm.request":
                self.call_agent[int(data["call"])] = data.get("agent")
            elif kind == "playout.started":
                seg_started_us[int(data["segment"])] = int(e["t_us"])
            elif kind == "llm.response":
                call = int(data["call"])
                reply_text_by_call[call] = str(data.get("text", ""))
                claims = data.get("claims") or ()
                if claims:
                    claims_by_call[call] = [
                        (c["intent"], int(c["first_word"]), int(c["last_word"])) for c in claims
                    ]
            elif kind == "tts.synthesized":
                stamps = [int(s) for s in data.get("stamps", ())]
                words = [str(w) for w in (data.get("words") or str(data.get("text", "")).split())]
                call_val = data.get("call")
                rkey = (
                    f"reply {int(call_val)}"
                    if call_val is not None
                    else f"utterance {int(data['utterance'])}"
                )
                for stamp, word in zip(stamps, words, strict=False):
                    stamp_to_word[stamp] = word
                    stamp_to_reply[stamp] = rkey
                if call_val is not None:
                    stamps_by_call.setdefault(int(call_val), []).append(
                        (int(data["part"]), stamps, words)
                    )

        stamp_to_intents: dict[int, set[str]] = {}
        for call, claim_list in claims_by_call.items():
            parts = sorted(stamps_by_call.get(call, ()))
            ordered_stamps = [stamp for _part, stamps, _words in parts for stamp in stamps]
            ordered_words = [w for _part, _stamps, words in parts for w in words]
            raw_text = reply_text_by_call.get(call, "")
            if raw_text and ordered_words:
                raw_words = strip_tts_markup(raw_text).split()
                spoken_words = ordered_words + _unsynthesized_tail(ordered_words, raw_words)
            else:
                spoken_words = ordered_words
            for intent, first, last in claim_list:
                if raw_text and spoken_words:
                    _p_first, p_last = project_word_span(raw_text, spoken_words, first, last)
                else:
                    p_last = last
                if 0 <= p_last < len(ordered_stamps):
                    stamp_to_intents.setdefault(ordered_stamps[p_last], set()).add(intent)

        # Build timeline merging real ledger events with per-word playout completion points
        # at their exact words_completed_us[pos] timestamps, clipped to what the user heard.
        entries: list[
            tuple[tuple[int, int, int, int], Event, set[str], tuple[str, str] | None]
        ] = []
        seen_stamps: set[int] = set()
        reply_built: dict[str, list[str]] = {}
        for e in raw_events:
            kind, data = e["kind"], e["data"]
            t_us, seq = int(e["t_us"]), int(e["seq"])
            if kind == "playout.finished":
                words_played = [int(s) for s in data.get("words_played", ())]
                completed = [int(t) for t in data.get("words_completed_us", ())]
                fallback_words = str(data.get("text_played", "")).split()
                if words_played:
                    seg_key = f"segment {int(data.get('segment', -1))}"
                    for pos, stamp in enumerate(words_played):
                        w_t = completed[pos] if pos < len(completed) else t_us
                        if not word_heard(w_t, hangup_us) or stamp in seen_stamps:
                            continue
                        seen_stamps.add(stamp)
                        rkey = stamp_to_reply.get(stamp, seg_key)
                        built = reply_built.setdefault(rkey, [])
                        prev_prefix = " ".join(built)
                        word_text = stamp_to_word.get(
                            stamp, fallback_words[pos] if pos < len(fallback_words) else ""
                        )
                        if word_text:
                            built.append(word_text)
                        curr_prefix = " ".join(built)
                        intents = set(stamp_to_intents.get(stamp, ()))
                        synth: Event = {
                            "seq": seq,
                            "t_us": w_t,
                            "source": e.get("source", "sink"),
                            "kind": _WORD_EVENT,
                            "data": {"stamp": stamp, "word": word_text, "text_played": curr_prefix},
                        }
                        entries.append(
                            ((w_t, seq, 0, pos), synth, intents, (prev_prefix, curr_prefix))
                        )
                elif data.get("text_played"):
                    seg_start = seg_started_us.get(int(data.get("segment", -1)))
                    if (
                        seg_start is None or audio_started_heard(seg_start, hangup_us)
                    ) and word_heard(t_us, hangup_us):
                        text_played = str(data["text_played"])
                        synth = {
                            "seq": seq,
                            "t_us": t_us,
                            "source": e.get("source", "sink"),
                            "kind": _WORD_EVENT,
                            "data": {
                                "stamp": None,
                                "word": text_played,
                                "text_played": text_played,
                            },
                        }
                        entries.append(((t_us, seq, 0, 0), synth, set(), ("", text_played)))
                entries.append(((t_us, seq, 1, 0), e, set(), None))
            else:
                entries.append(((t_us, seq, 1, 0), e, set(), None))

        entries.sort(key=lambda item: item[0])

        timeline: list[Event] = []
        self.times: list[int] = []
        self.seqs: list[int] = []
        state: str | None = None
        active_segments: set[int] = set()
        paused_segments: set[int] = set()

        for idx, (_key, e, intents, prefixes) in enumerate(entries):
            timeline.append(e)
            self.times.append(int(e["t_us"]))
            self.seqs.append(int(e["seq"]))
            kind, data = e["kind"], e["data"]
            if kind == _WORD_EVENT:
                if intents:
                    self.claim_plays[idx] = intents
                if prefixes is not None:
                    self.word_prefix[idx] = prefixes
            elif kind == "fw.agent_state_changed":
                new = data.get("new")
                state = new if isinstance(new, str) else state
            elif kind == "fw.bot_started_speaking":
                state = "speaking"
            elif kind == "fw.bot_stopped_speaking":
                state = "listening"
            elif kind == "playout.started":
                seg = int(data["segment"])
                if audio_started_heard(int(e["t_us"]), hangup_us):
                    self.heard_starts.add(idx)
                active_segments.add(seg)
                paused_segments.discard(seg)
            elif kind == "playout.paused":
                paused_segments.add(int(data["segment"]))
            elif kind == "playout.resumed":
                paused_segments.discard(int(data["segment"]))
            elif kind == "playout.finished":
                seg = int(data["segment"])
                active_segments.discard(seg)
                paused_segments.discard(seg)
            self.agent_states.append(state)
            self.audible.append(
                bool(active_segments - paused_segments)
                and audio_started_heard(int(e["t_us"]), hangup_us)
            )

        self.events: tuple[Event, ...] = tuple(timeline)

    def __len__(self) -> int:
        return len(self.events)

    def matches(self, formula: Formula) -> list[int]:
        """Sorted indices where ``formula`` holds (cached per formula object for this trace)."""
        found = self._index_cache.get(formula)
        if found is None:
            found = [i for i in range(len(self.events)) if formula.eval_at(self, i).ok]
            self._index_cache[formula] = found
        return found
