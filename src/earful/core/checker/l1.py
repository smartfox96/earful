"""L1. Progress: a turn that is owed a response gets one within its budget, and nothing
blocks the turns after it."""

from __future__ import annotations

from dataclasses import dataclass, field

from . import l1_faults
from . import policy as policies
from .report import CODES, ContractResult, Finding, result, verdict
from .view import Event, ModelCall, Speech, Spoken, View

MET, MISSED, SUPERSEDED = "met", "missed", "superseded"
WITHDRAWN = "the user took the turn back"
LEFT, CLOSED = "the user left", "the framework ended the conversation"
CANCELLED = "llm.cancelled_stream left the reply empty"
_WHY = {
    "run-ended": "the run ended before a deadline passed",
    "tool-unwitnessed": "a tool Earful does not witness was asked for, so whether it was called "
    "cannot be known",
}
AUDIO = "the first word of a reply starts playing"

Step = tuple[str, str, int | None, int]  # (milestone, status, reached, deadline)


class _Budget:
    def __init__(
        self, view: View, policy: policies.L1, speech: Speech, *, extra_eou_us: int = 0
    ) -> None:
        self.clock = max(speech.end, speech.delivery["t_us"])
        self._base = self.clock
        session = view.session_at(self.clock)
        self._end_of_turn = view.end_of_turn_us_at(self.clock) + extra_eou_us
        self._slack = policy.slack_us
        self._resume = session["false_interruption_timeout_us"] or 0
        self._later = sorted(
            (s for s in view.speeches if s.start > speech.start), key=lambda s: s.start
        )
        self._used = 0
        self._ended = (view.history or view.end)["t_us"]
        fault_end = l1_faults.fault_end_us(view)
        self._left = min((t for t in (view.hangup_us, fault_end) if t is not None), default=None)
        self._closed = view.closed_us
        self.withdrawn_by: Speech | None = None

    def settle(
        self, reached: int | None, chain_us: int, *, at_hangup: int | None = None
    ) -> tuple[str, int]:
        """Status and deadline of the external response; ``chain_us`` sums scripted delays."""
        while True:
            deadline = self._base + self._end_of_turn + chain_us + self._slack
            nxt = self._later[self._used] if self._used < len(self._later) else None
            if (
                nxt is not None
                and nxt.start < deadline
                and (reached is None or nxt.start < reached)
            ):
                if nxt.expects_reply and nxt.final is not None:
                    return SUPERSEDED, deadline
                if (
                    nxt.words
                    and not nxt.backchannel
                    and nxt.final is not None
                    and (reached is None or reached > nxt.start)
                ):
                    self.withdrawn_by = nxt
                    return WITHDRAWN, deadline
                self._used += 1
                self._base = max(self._base, nxt.end + self._resume)
                continue
            if reached is not None and reached <= deadline:
                return MET, deadline
            if at_hangup is not None and at_hangup == deadline:
                return MET, deadline
            if self._left is not None and self._left < deadline:
                return LEFT, deadline
            if self._closed is not None and self._closed < deadline:
                return CLOSED, deadline
            if reached is None and self._ended <= deadline:
                return "run-ended", deadline
            return MISSED, deadline


@dataclass
class _TurnTrace:
    """Budget accounting and diagnostic observations for one turn."""

    view: View
    policy: policies.L1
    speech: Speech
    chain: list[ModelCall]
    budget: _Budget
    used: list[Event | None] = field(default_factory=list)
    spoke: list[tuple[Spoken, int]] = field(default_factory=list)  # (spoken, delays before it)
    diagnostics: list[str] = field(default_factory=list)
    elapsed: int = 0
    silenced: bool = False
    silenced_at: int | None = None
    cancelled_empty: bool = False
    unwitnessed: bool = False

    def ttfb_of(self, item: Spoken | None) -> int:
        if item is not None and item.parts:
            base = int(item.parts[0].event["data"]["ttfb_us"])
            return base + l1_faults.reconnect_fault_us(self.view, self.speech, item)
        if item is not None:
            return int(self.view.providers["tts"]["ttfb_us"]) + l1_faults.reconnect_fault_us(
                self.view, self.speech, item
            )
        return int(self.view.providers["tts"]["ttfb_us"])

    def ttfb_of_call(self, call: ModelCall | None) -> int:
        parts = self.view.parts_of.get(call.call) if call is not None else None
        base = (
            int(parts[0].event["data"]["ttfb_us"])
            if parts
            else int(self.view.providers["tts"]["ttfb_us"])
        )
        if call is not None and parts:
            spoken = self.view.spoken_by_key.get(f"reply {call.call}")
            extra = (
                l1_faults.reconnect_fault_us(self.view, self.speech, spoken)
                if spoken is not None
                else 0
            )
            extra += sum(l1_faults.utterance_fault_us(self.view, p.utterance) for p in parts)
            return base + extra
        return base


def _walk_chain(trace: _TurnTrace, calls: list[ModelCall]) -> None:
    """Accumulate scripted provider/tool delays and diagnostic milestones along ``trace.chain``."""
    view = trace.view
    spoken_by_call = {item.call: item for item in view.spoken if item.call is not None}
    progress: list[tuple[int, int]] = []
    walked: set[int] = set()

    if not trace.chain:
        trace.diagnostics.append("no model call saw the turn")
    else:
        first = trace.chain[0]
        trace.used.append(first.request)
        walked.add(first.call)
        progress.append((first.request["seq"], 0))
        current: ModelCall | None = first
        rounds = 0
        while current is not None and current.response is not None:
            data = current.response["data"]
            trace.used.append(current.response)
            if current.words and current.call in spoken_by_call:
                trace.spoke.append((spoken_by_call[current.call], trace.elapsed))
            if not data["tool_calls"] or rounds >= trace.policy.max_steps:
                if (
                    not current.words
                    and not data["tool_calls"]
                    and l1_faults.call_cancelled_empty(view, current.call)
                ):
                    trace.cancelled_empty = True
                trace.elapsed += data["duration_us"] + l1_faults.call_fault_us(view, current.call)
                progress.append((current.response["seq"], trace.elapsed))
                break
            rounds += 1
            asked_at = current.answer["t_us"] + data["duration_us"]
            ran = [
                view.invocation_of[tc["call_id"]]
                for tc in data["tool_calls"]
                if tc["call_id"] in view.invocation_of
            ]
            rest = [tc for tc in data["tool_calls"] if tc["call_id"] not in view.invocation_of]
            refused = [r for r in (view.refusal(tc["call_id"]) for tc in rest) if r is not None]
            never = [tc["name"] for tc in rest if view.refusal(tc["call_id"]) is None]
            if any(name not in view.witnessed_tools for name in never):
                trace.unwitnessed = True
                trace.diagnostics.append(
                    f"round {rounds}: unwitnessed tool(s) {', '.join(never)} requested"
                )
                break
            if never:
                trace.diagnostics.append(
                    f"round {rounds}: requested tool(s) {', '.join(never)} never ran"
                )
                trace.elapsed += data["duration_us"] + l1_faults.call_fault_us(view, current.call)
                break
            trace.used += [t.called for t in ran] + refused
            ids = {t.tool for t in ran}
            latency = sum(
                e.timed_out["data"]["after_us"]
                if e.timed_out
                else e.requested["data"]["latency_us"]
                for e in view.effects.values()
                if e.requested["data"]["tool"] in ids
            )
            audio = trace.ttfb_of_call(current) + view.audio_us(current) if current.words else 0
            wait = max((trace.policy.tool_wait_us.get(t.name, 0) for t in ran), default=0)
            trace.elapsed += (
                data["duration_us"]
                + l1_faults.call_fault_us(view, current.call)
                + audio
                + latency
                + wait
            )
            outcomes = [t.outcome for t in ran if t.outcome is not None]
            done = len(outcomes) == len(ran) and all(
                o["kind"] != "tool.cancelled" for o in outcomes
            )
            if not done:
                unfinished = [
                    t.name
                    for t in ran
                    if t.outcome is None or t.outcome["kind"] == "tool.cancelled"
                ]
                trace.diagnostics.append(
                    f"round {rounds}: tool(s) {', '.join(unfinished)} did not finish"
                )
                break
            trace.used += outcomes
            last_seq = max([o["seq"] for o in outcomes] + [r["seq"] - 1 for r in refused])
            progress.append((last_seq, trace.elapsed))
            if not refused and not any(o["data"]["expects_reply"] for o in outcomes):
                trace.silenced = True
                trace.silenced_at = max([o["t_us"] for o in outcomes] + [asked_at for _ in refused])
                break
            follow = next((c for c in calls if c.request["seq"] > last_seq), None)
            if follow is None or follow not in trace.chain:
                trace.diagnostics.append(
                    f"round {rounds}: no follow-up model call after tools returned"
                )
                break
            current = follow
            walked.add(current.call)

    # Repeat model calls for the same turn outside the main tool chain.
    for call in trace.chain:
        if call.words and call.call not in walked and call.call in spoken_by_call:
            before = max((spent for seq, spent in progress if seq < call.request["seq"]), default=0)
            trace.spoke.append((spoken_by_call[call.call], before))

    # Direct spoken utterances (e.g. llm_node without ScriptedLLM, or say/TTSSpeakFrame in a tool)
    # generated after this turn opened also satisfy external liveness.
    for item in view.spoken:
        if item.call is not None or not item.parts:
            continue
        started_us = int(item.parts[0].event["data"]["started_us"])
        if item.born["seq"] <= trace.speech.delivery["seq"] and started_us < trace.speech.end:
            continue
        if started_us < trace.speech.segment_start:
            continue
        before = max((spent for seq, spent in progress if seq < item.born["seq"]), default=0)
        trace.spoke.append((item, before))


def _evaluate_turn(
    view: View, policy: policies.L1, speech: Speech, chain: list[ModelCall], calls: list[ModelCall]
) -> tuple[_TurnTrace, Step]:
    budget = _Budget(
        view, policy, speech, extra_eou_us=l1_faults.turn_fault_us(view, speech, chain)
    )
    trace = _TurnTrace(view, policy, speech, chain, budget, used=[speech.delivery])
    _walk_chain(trace, calls)

    def budget_of(item: Spoken, before: int) -> int:
        extra = 0
        if item.call is not None:
            extra = int(view.calls[item.call].answer["data"]["duration_us"]) + (
                l1_faults.call_fault_us(view, item.call)
            )
        return before + extra + trace.ttfb_of(item)

    heard: list[tuple[int, Spoken, int]] = []
    at_hangup: list[tuple[int, Spoken, int]] = []
    left = view.hangup_us
    for item, before in trace.spoke:
        playout = view.playouts[item.key]
        if playout.first_audible_us is not None and playout.first_audible_us >= speech.start:
            heard.append((playout.first_audible_us, item, before))
        elif (
            left is not None
            and playout.first_started_us == left
            and playout.first_started_us >= speech.start
        ):
            at_hangup.append((playout.first_started_us, item, before))

    def _settle(
        milestone: str, reached: int | None, chain_us: int, *, hangup_at: int | None = None
    ) -> Step:
        status, deadline = trace.budget.settle(reached, chain_us, at_hangup=hangup_at)
        if status == WITHDRAWN and trace.budget.withdrawn_by is not None:
            trace.used.append(trace.budget.withdrawn_by.delivery)
            return (WITHDRAWN, MET, trace.budget.withdrawn_by.start, deadline)
        if status == MET and reached is None and hangup_at is not None:
            return (milestone, status, hangup_at, deadline)
        return (milestone, status, reached, deadline)

    if heard:
        at, item, before = min(heard, key=lambda h: (h[0], h[1].born["seq"]))
        playout = view.playouts[item.key]
        trace.used += playout.events
        trace.used += [s.started for s in playout.segments]
        return trace, _settle(AUDIO, at, budget_of(item, before))

    if at_hangup:
        at, item, before = min(at_hangup, key=lambda h: (h[0], h[1].born["seq"]))
        step = _settle(AUDIO, None, budget_of(item, before), hangup_at=at)
        if step[1] == MET:
            playout = view.playouts[item.key]
            trace.used += playout.events
            trace.used += [s.started for s in playout.segments]
            return trace, step

    if trace.silenced:
        return trace, _settle("a tool asked for silence", trace.silenced_at, trace.elapsed)

    if trace.cancelled_empty:
        return trace, (AUDIO, CANCELLED, None, 0)

    if trace.unwitnessed:
        return trace, (AUDIO, "tool-unwitnessed", None, 0)

    if trace.spoke:
        trace.diagnostics.append("a response was generated but no audio became audible at the sink")
        chain_us = max(budget_of(item, before) for item, before in trace.spoke)
    else:
        chain_us = trace.elapsed + trace.ttfb_of(None)
    return trace, _settle(AUDIO, None, chain_us)


def check(view: View, policy: policies.L1) -> ContractResult:
    verdicts, notes = [], []
    calls = [c for c in view.calls.values() if not c.request["data"].get("side")]
    by_index = {s.index: s for s in view.speeches}
    latest_turn: dict[int, int | None] = {}
    for shown in view.contexts:
        if shown.call is None:
            continue
        owed = [
            s
            for _item, s in shown.holds.speeches
            if by_index[s].expects_reply
            and by_index[s].final is not None
            and by_index[s].delivery["seq"] < shown.event["seq"]
        ]
        latest_turn[shown.call] = owed[-1] if owed else None

    stalled_reported = False
    for speech in view.delivered:
        if not speech.expects_reply:
            continue
        chain = [c for c in calls if latest_turn.get(c.call) == speech.index]
        trace, step = _evaluate_turn(view, policy, speech, chain, calls)
        name, status, reached, deadline = step
        budget, used = trace.budget, trace.used
        instance = {"speech": speech.index}
        audio_reached = reached if name == AUDIO else None
        measures = {
            "clock_start_us": budget.clock,
            "time_to_first_model_call_us": chain[0].request["t_us"] - budget.clock
            if chain
            else None,
            "time_to_first_audio_us": audio_reached - budget.clock
            if audio_reached is not None
            else None,
            "milestones": [
                {
                    "milestone": name,
                    "status": status,
                    "reached_us": reached,
                    "deadline_us": deadline,
                }
            ],
        }
        silenced = name == "a tool asked for silence" and status == MET
        flags = ["silenced_by_a_tool"] if silenced else []

        if status == MISSED or (status == "run-ended" and view.stalled):
            if view.stalled and reached is None:
                stalled_reported = True
                reason = view.stalled_reason or "the run did not settle within the drain timeout"
                detail = f"{name}: stalled ({reason}; deadline {deadline} us)"
                findings = [Finding("stalled", detail)]
            else:
                how = (
                    f"happened {reached - deadline} us after its deadline"
                    if reached is not None
                    else "never happened"
                )
                findings = [Finding("milestone 3", f"{name}: {how} (deadline {deadline} us)")]
            for diag in trace.diagnostics:
                notes.append(f"speech {speech.index} diagnostic: {diag}")
            verdicts.append(
                verdict(
                    "L1",
                    instance,
                    f"the turn of speech {speech.index} did not progress in time",
                    events=used,
                    findings=findings,
                    measures=measures,
                    flags=flags,
                )
            )
        elif status == SUPERSEDED:
            notes.append(
                f"speech {speech.index}: the user spoke again before a response was due; "
                "the later speech carries the obligation"
            )
        elif status == LEFT:
            notes.append(f"speech {speech.index}: the user hung up before a response was due")
        elif status == CLOSED:
            notes.append(
                f"speech {speech.index}: the framework ended the conversation before a response "
                "was due"
            )
        elif status == CANCELLED:
            notes.append(
                f"speech {speech.index}: llm.cancelled_stream left the reply empty, so no reply "
                "was owed"
            )
        elif status in CODES:
            verdicts.append(
                verdict(
                    "L1",
                    instance,
                    f"cannot tell whether the turn of speech {speech.index} progressed",
                    events=used,
                    measures=measures,
                    flags=flags,
                    missing=[(status, _WHY[status])],
                )
            )
        else:
            if budget.withdrawn_by is not None and name == WITHDRAWN:
                summary = (
                    f"the turn of speech {speech.index} was taken back by speech "
                    f"{budget.withdrawn_by.index}"
                )
            elif silenced:
                summary = (
                    f"the turn of speech {speech.index} progressed; its tool asked for silence"
                )
            else:
                summary = f"the turn of speech {speech.index} got its response in time"
            verdicts.append(
                verdict(
                    "L1",
                    instance,
                    summary,
                    events=used,
                    measures=measures,
                    flags=flags,
                )
            )

    if view.stalled and not stalled_reported:
        reason = view.stalled_reason or "the run did not settle within the drain timeout"
        verdicts.append(
            verdict(
                "L1",
                {"run": "stalled"},
                "the conversation stalled before settling",
                events=[view.end],
                findings=[Finding("stalled", reason, (view.end["seq"],))],
            )
        )
    return result("L1", policy, verdicts, notes)


def open_deadline(events: list[Event], now_us: int) -> int | None:
    """The latest deadline of a turn not yet answered, if it falls at or after ``now_us``."""
    policy = policies.parse_all(events[0]["data"]["contracts"])["L1"]
    end = {"kind": "run.end", "source": "harness", "t_us": now_us, "seq": len(events), "data": {}}
    judged = check(View([*events, end]), policy)
    due = [
        milestone["deadline_us"]
        for v in judged.verdicts
        for milestone in v.measures.get("milestones", ())
        if milestone["status"] == "run-ended"
    ]
    return max(due, default=None)
