"""A ledger, read once into the records the contracts reason about."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Any

from ..context_policy import ContextPolicy
from ..semantic_vad import semantic_vad_wait_us
from ..unicode_alnum import is_alnum
from .memory import Holds, holds
from .playing import Playing
from .policy import PolicyError
from .records import (
    Effect,
    Event,
    ModelCall,
    Playout,
    Segment,
    Speech,
    Spoken,
    ToolInvocation,
    Utterance,
    unseeded,
)
from .wording import spoken_words_of

# Client libraries whose request reaches the server after a same-instant event of the
# caller's step: httpx on httpcore 1 (measured on 0.28.1); aiohttp and httpx2 order as the step.
UNORDERED_HTTP_CLIENTS = ("httpx",)


@dataclass(frozen=True)
class Shown:
    """One model context or the final history, with what it holds read by id."""

    label: str
    event: Event
    items: list[dict[str, Any]]
    holds: Holds
    call: int | None = None  # None for history.final


class View(Playing):
    def __init__(self, events: list[Event]) -> None:
        self.events = events
        self.header = events[0]["data"]
        self.scenario = self.header["scenario"]
        self.session = self.scenario["session"]
        self.providers = self.scenario["providers"]
        self.end = events[-1]
        # When the framework ended the conversation on its own, as run.end records it.
        closed = self.end["data"].get("closed") if self.end["kind"] == "run.end" else None
        self.closed_us: int | None = closed["t_us"] if isinstance(closed, dict) else None
        # The application's work still running at the end, which may write after it.
        self.pending: list[str] = (
            list(self.end["data"].get("pending", ())) if self.end["kind"] == "run.end" else []
        )
        self.stalled: bool = (
            bool(self.end["data"].get("stalled")) if self.end["kind"] == "run.end" else False
        )
        self.stalled_reason: str | None = (
            self.end["data"].get("stalled_reason") if self.end["kind"] == "run.end" else None
        )
        try:
            self.context_policy: ContextPolicy = ContextPolicy.from_json(
                self.scenario.get("context_policy")
            )
        except ValueError as exc:
            raise PolicyError(str(exc)) from exc
        self.origin: Event | None = None
        self.hangup: Event | None = None
        self.calls: dict[int, ModelCall] = {}
        self.utterances: dict[int, Utterance] = {}
        self.segments: dict[int, Segment] = {}
        self.tools: dict[int, ToolInvocation] = {}
        self.effects: dict[int, Effect] = {}
        self.http_requests: dict[int, Event] = {}
        self.commands: list[Event] = []
        self.commits: list[Event] = []
        self.raised: list[Event] = []
        self.config_changes: list[Event] = []
        self.faults_injected: list[Event] = []
        self.history: Event | None = None
        self.seeded: list[dict[str, Any]] = [dict(i) for i in self.scenario.get("history", [])]
        self.intents: dict[str, dict[str, Any]] = {
            it["intent"]: it for it in self.scenario["intents"]
        }
        self.request_of: dict[str, ModelCall] = {}  # tool call id -> the model call that asked
        self.asked: dict[str, dict[str, Any]] = {}  # tool call id -> the call as the model made it

        speech_events: dict[int, dict[str, Event]] = {}
        for e in events:
            kind, d = e["kind"], e["data"]
            if kind == "user.origin":
                self.origin = e
            elif kind == "user.hangup":
                self.hangup = e
            elif kind in ("user.vad_start", "user.vad_end", "user.transcript_final"):
                speech_events.setdefault(d["speech"], {})[kind] = e
            elif kind == "llm.request":
                if (
                    self.seeded
                    and not d.get("side")
                    and not any(not c.request["data"].get("side") for c in self.calls.values())
                ):
                    # IDs distinguish a seeded message from a later identical transcript.
                    unseeded(d["items"], self.seeded, identify=True)
                self.calls[d["call"]] = ModelCall(d["call"], e, seeded=self.seeded)
            elif kind == "llm.response":
                self.calls[d["call"]].response = e
                for tool_call in d["tool_calls"]:
                    self.request_of[tool_call["call_id"]] = self.calls[d["call"]]
                    self.asked[tool_call["call_id"]] = tool_call
            elif kind == "tts.synthesized":
                self.utterances[d["utterance"]] = Utterance(
                    d["utterance"], e, d["call"], d["part"], d["text"].split(), d["stamps"]
                )
            elif kind == "playout.started":
                self._segment(d["segment"]).started = e
            elif kind == "playout.paused":
                self._segment(d["segment"]).pauses.append((e, None))
            elif kind == "playout.resumed":
                pauses = self._segment(d["segment"]).pauses
                pauses[-1] = (pauses[-1][0], e)
            elif kind == "playout.finished":
                self._segment(d["segment"]).finished = e
            elif kind.startswith("sink."):
                self.commands.append(e)
            elif kind == "tool.called":
                self.tools[d["tool"]] = ToolInvocation(d["tool"], d["name"], d["call_id"], e)
            elif kind in ("tool.returned", "tool.raised", "tool.cancelled"):
                self.tools[d["tool"]].outcome = e
            elif kind == "http.requested":
                self.http_requests[d["request"]] = e
            elif kind == "effect.requested":
                self.effects[d["request"]] = Effect(d["request"], d["intent"], e)
            elif kind in ("effect.committed", "effect.deduplicated", "effect.failed"):
                self.effects[d["request"]].outcome = e
            elif kind == "effect.timed_out":
                self.effects[d["request"]].timed_out = e
            elif kind == "memory.committed":
                self.commits.append(e)
            elif kind == "app.raised":
                self.raised.append(e)
            elif kind == "app.config_changed" and d.get("what") == "options":
                self.config_changes.append(e)
            elif kind == "provider.fault_injected":
                self.faults_injected.append(e)
            elif kind == "history.final":
                self.history = e

        t0 = self.origin["t_us"] if self.origin else None
        self.speeches: list[Speech] = []
        for s in self.scenario["speeches"]:
            seen = speech_events.get(s["speech"], {})
            start_us = (t0 or 0) + s["start_us"]
            end_us = (t0 or 0) + s["end_us"]
            self.speeches.append(
                Speech(
                    index=s["speech"],
                    # Without an origin the true times are unknown; such a speech has no events.
                    start=start_us,
                    end=end_us,
                    transcript=s["transcript"],
                    expects_reply=s["expects_reply"],
                    backchannel=s["backchannel"],
                    retires=tuple(s["retires"]),
                    vad_start=seen.get("user.vad_start"),
                    vad_end=seen.get("user.vad_end"),
                    segment_start=start_us,
                    final=seen.get("user.transcript_final"),
                )
            )

        # Speeches of one VAD segment share its start and end reports.
        min_silence = self.providers["vad"]["min_silence_us"]
        min_speech = self.providers["vad"]["min_speech_us"]
        heard: list[list[Speech]] = []
        for speech in sorted(self.speeches, key=lambda sp: sp.start):
            if heard and speech.start - heard[-1][-1].end < min_silence:
                heard[-1].append(speech)
            elif speech.end - speech.start >= min_speech:
                heard.append([speech])
        for group in heard:
            for speech in group:
                speech.vad_start, speech.vad_end = group[0].vad_start, group[-1].vad_end
                speech.segment_start, speech.segment_end = group[0].start, group[-1].end

    def _segment(self, number: int) -> Segment:
        return self.segments.setdefault(number, Segment(number))

    @cached_property
    def replies(self) -> list[ModelCall]:
        return [
            c
            for c in self.calls.values()
            if c.words and (not c.request["data"].get("side") or c.call in self.parts_of)
        ]

    @cached_property
    def parts_of(self) -> dict[int, list[Utterance]]:
        """Model call -> its synthesized utterances, in part order."""
        by_call: dict[int, list[Utterance]] = {}
        for u in self.utterances.values():
            if u.call is not None:
                by_call.setdefault(u.call, []).append(u)
        for parts in by_call.values():
            parts.sort(key=lambda u: (u.part, u.utterance))
        return by_call

    @cached_property
    def spoken(self) -> list[Spoken]:
        out = [
            Spoken(
                f"reply {c.call}",
                {"reply": c.call},
                c.words,
                c.answer,
                c.call,
                list(self.parts_of.get(c.call, ())),
            )
            for c in self.replies
        ]
        out += [
            Spoken(
                f"utterance {u.utterance}",
                {"utterance": u.utterance},
                u.words,
                u.event,
                None,
                [u],
            )
            for u in self.utterances.values()
            if u.call is None and u.words
        ]
        return sorted(out, key=lambda item: item.born["seq"])

    @cached_property
    def spoken_by_key(self) -> dict[str, Spoken]:
        return {item.key: item for item in self.spoken}

    def end_us(self, item: Spoken, words: int) -> int:
        """Microseconds of audio in the first ``words`` words; unsynthesized words are estimated."""
        left = words
        known = 0
        taken = 0
        for part in item.parts:
            if left <= 0:
                break
            d = part.event["data"]
            samples = d["word_samples"][:left]
            known += -(-sum(samples) * 1_000_000 // d["sample_rate"])
            taken += len(samples)
            left -= len(samples)
        per_letter = self.providers["tts"]["seconds_per_letter_us"]
        rest = spoken_words_of(item)[taken:words]
        return known + sum((sum(is_alnum(ch) for ch in word) or 1) * per_letter for word in rest)

    def audio_us(self, call: ModelCall) -> int:
        """Microseconds of audio in a reply: as synthesized, else estimated."""
        parts = self.parts_of.get(call.call)
        if parts:
            return sum(part.audio_us for part in parts)
        per_letter = self.providers["tts"]["seconds_per_letter_us"]
        return sum((sum(is_alnum(ch) for ch in word) or 1) * per_letter for word in call.words)

    def agent_of(self, event: Event) -> str | None:
        """The active agent label for a model request, response, or direct utterance, if known."""
        if event["kind"] in ("llm.request", "tts.synthesized"):
            agent = event["data"].get("agent")
            return agent if isinstance(agent, str) else None
        if event["kind"] == "llm.response":
            call = self.calls.get(event["data"]["call"])
            return self.agent_of(call.request) if call is not None else None
        return None

    @cached_property
    def witnessed_tools(self) -> set[str]:
        """Tools whose every call the ledger records with the call id the model gave."""
        seen = {t.name for t in self.tools.values() if t.call_id is not None}
        unlinked = {t.name for t in self.tools.values() if t.call_id is None}
        return (set(self.scenario["witnessed_tools"]) | seen) - unlinked

    def unaccounted_calls(self, intent: str) -> list[Event]:
        """Calls of the intent's tools that made no write, if the backend saw none for it."""
        if any(e.intent == intent for e in self.effects.values()):
            return []  # the backend is where this intent is written: its record is complete
        wrote = {e.requested["data"]["tool"] for e in self.effects.values()}
        tools = self.intents[intent]["tools"]
        return [t.called for t in self.tools.values() if t.name in tools and t.tool not in wrote]

    def requests_for(self, intent: str) -> list[Event]:
        """The HTTP requests naming the intent's route that the server accepted a connection
        for: received, whether or not the server read them."""
        return [e for e in self.http_requests.values() if e["data"]["intent"] == intent]

    def write_order_unknown(self, effect: Effect) -> bool:
        """Whether an HTTP write's instant may not order against events of the same instant
        as its caller's step does: measured for each client release (tests/test_http_seam.py)."""
        request = self.http_requests.get(effect.requested["data"].get("http", -1))
        client = "" if request is None else str(request["data"].get("client", ""))
        return client.split(" ")[0] in UNORDERED_HTTP_CLIENTS

    @cached_property
    def invocation_of(self) -> dict[str, ToolInvocation]:
        """Call id -> the invocation the tool witness recorded for it."""
        return {t.call_id: t for t in self.tools.values() if t.call_id is not None}

    def refusal(self, call_id: str) -> Event | None:
        """The first model context showing an error result for a call no witnessed tool received."""
        if call_id in self.invocation_of:
            return None
        for call in self.calls.values():
            if any(
                i["type"] == "function_call_output" and i["call_id"] == call_id and i["is_error"]
                for i in call.items
            ):
                return call.request
        return None

    def session_at(self, t_us: int) -> dict[str, Any]:
        """Effective session options at ``t_us``, overlaying runtime ``app.config_changed``."""
        if not self.config_changes:
            return self.session
        out = dict(self.session)
        for event in self.config_changes:
            if event["t_us"] <= t_us:
                out.update(event["data"]["session"])
        return out

    @cached_property
    def end_of_turn_us(self) -> int:
        """The longest the framework can take, once the user stops, to decide the turn is over."""
        return self.providers["vad"]["min_silence_us"] + self.session["min_endpointing_delay_us"]

    def end_of_turn_us_at(self, t_us: int) -> int:
        """The longest the framework can take at ``t_us`` to decide a turn is over."""
        return int(self.providers["vad"]["min_silence_us"]) + int(
            self.session_at(t_us)["min_endpointing_delay_us"]
        )

    def _turn_eou_us(self, speech: Speech, clock_t: int) -> int:
        """Effective EOU wait for ``speech`` including semantic VAD and ``turn.late_eou``."""
        base = self.end_of_turn_us_at(clock_t)
        extra = 0
        seen: set[int] = set()
        next_start = min(
            (s.start for s in self.speeches if s.start > speech.start),
            default=None,
        )
        for e in self.faults_injected:
            if e["data"]["of"] != "turn.late_eou":
                continue
            matches = e["data"]["nth"] == speech.index + 1 or (
                speech.end <= e["t_us"] <= clock_t + base
                and (next_start is None or e["t_us"] < next_start)
            )
            if matches and e["seq"] not in seen:
                seen.add(e["seq"])
                extra += int(e["data"]["us"] or 0)
        extra_opts = self.session_at(clock_t).get("extra_options")
        rt_td = extra_opts.get("realtime_turn_detection") if isinstance(extra_opts, dict) else None
        if isinstance(rt_td, dict) and rt_td.get("type") == "semantic_vad":
            sem_us = semantic_vad_wait_us(speech.transcript, str(rt_td.get("eagerness", "auto")))
            extra += max(0, sem_us - base)
        return base + extra

    def turn_over_us(self, speech: Speech) -> int:
        """The latest instant the framework can decide the turn holding ``speech`` is over."""

        def stopped(s: Speech) -> int:
            return max(s.end, s.final["t_us"]) if s.final else s.end

        t = stopped(speech)
        over = t + self._turn_eou_us(speech, t)
        for later in sorted(self.speeches, key=lambda s: s.start):
            if later.start <= speech.start:
                continue
            if later.start >= over:
                break
            t_later = stopped(later)
            over = max(over, t_later + self._turn_eou_us(later, t_later))
        return over

    def stopped_as_it_ended(self, playout: Playout, words: int) -> bool:
        """Whether all its ``words`` played and a pause or clear reached the sink as they ended."""
        done = playout.settled
        if done is None or playout.played < words:
            return False
        ended = {playout.completed_us.get(words - 1)}
        if not done["data"]["interrupted"]:
            ended.add(done["t_us"])  # the framework learns of the end when the sink reports it
        return any(
            e["kind"] in ("sink.pause", "sink.clear") and e["t_us"] in ended for e in self.commands
        )

    @cached_property
    def delivered(self) -> list[Speech]:
        return sorted((s for s in self.speeches if s.final), key=lambda s: s.delivery["seq"])

    @cached_property
    def unheard(self) -> list[Speech]:
        """Speeches with words that no recognizer heard: the framework or application did not
        deliver audio to an active recognizer."""
        if self.origin is None:
            return []
        ended = (self.history or self.end)["t_us"]
        delay = {s["speech"]: s["stt_delay_us"] for s in self.scenario["speeches"]}
        return [
            s
            for s in self.speeches
            if s.words and s.final is None and s.end + delay[s.index] <= ended
        ]

    @cached_property
    def handoffs(self) -> list[Event]:
        return sorted(
            (
                t.outcome
                for t in self.tools.values()
                if t.outcome is not None
                and t.outcome["kind"] == "tool.returned"
                and t.outcome["data"].get("handoff")
            ),
            key=lambda e: e["seq"],
        )

    @cached_property
    def committed(self) -> list[Shown]:
        """Each assistant message recorded at its public framework commit hook."""
        out: list[Shown] = []
        for idx, event in enumerate(self.commits, 1):
            items = [event["data"]["item"]]
            out.append(Shown(f"commit {idx}", event, items, holds(items), None))
        return out

    @cached_property
    def contexts(self) -> list[Shown]:
        """Each model context, then the final chat history, without starting seeded items."""
        out: list[Shown] = []
        for c in self.calls.values():
            if c.request["data"].get("side"):
                continue
            items = c.items
            out.append(Shown(f"call {c.call}", c.request, items, holds(items), c.call))
        if self.history is not None:
            items = unseeded(self.history["data"]["items"], self.seeded)
            out.append(Shown("final history", self.history, items, holds(items), None))
        return out


__all__ = [
    "Effect",
    "Event",
    "Holds",
    "ModelCall",
    "Playout",
    "Segment",
    "Shown",
    "Speech",
    "Spoken",
    "ToolInvocation",
    "Utterance",
    "View",
    "unseeded",
]
