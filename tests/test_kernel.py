"""A session and an independent worker exercise the same ports without either SDK."""

import asyncio
from contextlib import asynccontextmanager

import pytest

from earful.core.ledger import Ledger
from earful.scripted.case import Case, Delay, DrainOptions, Fault, check_case
from earful.scripted.clock import QUIET_FOR_US, now_us, run_virtual
from earful.scripted.header import declarations
from earful.scripted.kernel.ports import Ended, RunPorts
from earful.scripted.kernel.run import run
from earful.scripted.model import Replies, Reply
from earful.scripted.parties.activity import Activity
from earful.scripted.parties.model import fragments
from earful.scripted.parties.stt import Recognition
from earful.scripted.parties.vad import detections
from earful.scripted.world import UserSpeech


def _header(case):
    return {
        **declarations(case, (), {}),
        "session": {
            "min_interruption_duration_us": 0,
            "false_interruption_timeout_us": None,
            "min_endpointing_delay_us": 0,
            "max_endpointing_delay_us": 0,
            "turn_detection": None,
            "extra_options": {},
        },
        "providers": {
            "vad": {"min_speech_us": 0, "min_silence_us": 0},
            "tts": {"seconds_per_letter_us": 60_000, "ttfb_us": 0},
            "sink": {"can_pause": False},
            "backend": {"mode": "plain"},
        },
    }


async def _writes_later():
    await asyncio.sleep(100)


def _reminds_later():
    pass


def _run_stub(*, hangup=None, early=False, contracts=None, leaves=False):
    calls = []
    case = Case(
        "stub", [UserSpeech(0, 0.25, "hello", stt_delay=0.75)], lambda _: Reply(), hangup=hangup
    )
    case.contracts = contracts or {}

    @asynccontextmanager
    async def build(case, context):
        script = Recognition(case.speeches)
        reply = Activity()
        completed = asyncio.get_running_loop().create_future()

        def end(reason):
            if not completed.done():
                completed.set_result(Ended(context.ledger.now_us(), reason))

        async def deliver():
            context.origin.mark("pipeline", now_us())
            async for event in script.events(now_us()):
                if event.final:
                    context.ledger.append(
                        "world", "user.transcript_final", speech=event.speech, text=event.text
                    )
            with reply.working():
                await asyncio.sleep(2)
            calls.append(("reply finished", now_us()))

        async def start():
            calls.append(("start", now_us()))
            nonlocal task
            task = asyncio.create_task(deliver())
            if early:
                asyncio.get_running_loop().call_later(0.1, end, "the stub hung up")
            if leaves:
                left.append(asyncio.create_task(_writes_later()))
                asyncio.get_running_loop().call_later(100, _reminds_later)
                asyncio.get_running_loop().call_later(100, print)  # Python's, not the stub's
            return completed

        async def drain():
            calls.append(("drain", now_us()))
            end("asked")

        async def disconnect():
            assert context.disconnected.is_set()
            calls.append(("disconnect", now_us()))
            task.cancel()
            end("disconnected")

        async def close():
            calls.append(("close", now_us()))

        def history():
            calls.append(("history", now_us()))
            return {"read_from": "stub", "items": []}

        task = None
        left = []
        try:
            yield RunPorts(
                config=lambda: _header(case),
                start=start,
                input=script,
                parties={"the stub is speaking": script, "the stub is replying": reply},
                running=list,
                drain=drain,
                disconnect=disconnect,
                history=history,
                close=close,
            )
        finally:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            calls.append(("restore", now_us()))

    result = run(
        case,
        3,
        drain=DrainOptions(0.1, 5),
        virtual=True,
        require_valid=not early,
        framework={"name": "stub", "version": "1"},
        validate=lambda case, _: check_case(case),
        build=build,
        result_of=lambda result, _: result,
    )
    return result, calls


def test_kernel_waits_for_party_work_before_drain_and_history():
    result, calls = _run_stub()
    assert result.invalid == []
    assert [name for name, _ in calls] == [
        "start",
        "reply finished",
        "drain",
        "history",
        "close",
        "restore",
    ]
    assert calls[2][1] >= 3_000_000
    assert [e["kind"] for e in result.events] == [
        "run.start",
        "user.origin",
        "user.transcript_final",
        "history.final",
        "run.end",
    ]


def _deadline(result):
    (verdict,) = result.report.results["L1"].verdicts
    (milestone,) = verdict.measures["milestones"]
    return milestone["deadline_us"], [f.code for f in verdict.findings]


def test_the_run_lasts_until_a_deadline_a_contract_reads_has_passed():
    result, calls = _run_stub(contracts={"L1": {"slack_us": 4_000_000}})
    # The stub makes no model call: the turn's first milestone is missed once it is due.
    deadline, _ = _deadline(result)
    assert calls[2] == ("drain", deadline + 1 + QUIET_FOR_US)  # past it, then quiet again
    assert result.report.outcome("L1") == "fail"


def test_a_deadline_past_the_drain_timeout_is_not_waited_for():
    result, calls = _run_stub(contracts={"L1": {"slack_us": 10_000_000}})
    deadline, codes = _deadline(result)
    assert calls[2][1] < deadline and codes == ["run-ended"]


def test_kernel_disconnects_on_the_declared_instant_before_final_history():
    result, calls = _run_stub(hangup=0.5)
    assert [name for name, _ in calls] == ["start", "disconnect", "history", "close", "restore"]
    assert calls[1][1] == 500_000
    assert [(e["kind"], e["t_us"]) for e in result.events[-3:]] == [
        ("user.hangup", 500_000),
        ("history.final", 600_000),
        ("run.end", 600_000),
    ]


def test_a_framework_that_ends_before_the_input_ends_the_run_with_its_reason():
    result, calls = _run_stub(early=True)
    assert result.invalid == []
    assert [name for name, _ in calls] == ["start", "history", "close", "restore"]
    assert result.events[-1]["data"]["closed"] == {"t_us": 100_000, "reason": "the stub hung up"}
    assert all("schema_minor" not in e for e in result.events)


def test_timed_parties_deliver_their_events_without_framework_scheduling():
    speech = UserSpeech(0, 0.3, "one two three", stt_delay=0.2)
    assert [(e.kind, e.at_us) for e in detections([speech], 50_000, 100_000)] == [
        ("start", 50_000),
        ("end", 400_000),
    ]

    async def deliver():
        script = Recognition([speech])
        assert not script.quiet()
        events = [(e.text, e.final, now_us()) async for e in script.events(0)]
        assert script.quiet() and script.last_us == 500_000
        reply = Reply("abcdef", ttft=0.1, duration=0.3)
        replies = Replies()
        ledger = Ledger(now_us)
        ledger.append("harness", "run.start", case="model timing")
        chunks = [
            (chunk, now_us())
            async for chunk in fragments(ledger, 1, reply, [], [], {}, {}, replies)
        ]
        return events, chunks

    events, chunks = run_virtual(deliver)
    assert events == [
        ("one", False, 75_000),
        ("one two", False, 150_000),
        ("one two three", False, 225_000),
        ("one two three", True, 500_000),
    ]
    assert chunks == [("abc", 600_000), ("def", 800_000)]


@pytest.mark.parametrize(
    ("fields", "first"),
    [
        ({"speeches": [UserSpeech(2, 1, "")], "backend_mode": "unknown"}, "ends at 1 s"),
        (
            {"delays": [Delay("llm.ttft", 1, 0)] * 2, "faults": [Fault("invalid", 1)]},
            "declared more than once",
        ),
        (
            {"faults": [Fault("backend.timeout", 1), Fault("backend.error", 1)], "hangup": 1},
            "how long the caller waits",
        ),
    ],
)
def test_authored_refusals_keep_the_first_error(fields, first):
    args = {"name": "invalid", "speeches": [], "policy": lambda _: Reply(), **fields}
    with pytest.raises(ValueError, match=first):
        check_case(Case(**args))


def test_the_application_work_still_running_at_the_end_is_named_in_run_end():
    result, _ = _run_stub(leaves=True)
    assert result.events[-1]["data"]["pending"] == ["task _writes_later", "timer _reminds_later"]
    assert result.report.pending == ("task _writes_later", "timer _reminds_later")
    assert "pending" not in _run_stub()[0].events[-1]["data"]


def test_a_transcript_goes_to_each_recognizer_that_heard_its_speech_end_and_none_if_none_did():
    speeches = [UserSpeech(0, 1.0, "first words"), UserSpeech(2.5, 3.0, "second words")]

    async def deliver():
        script = Recognition(speeches)
        sent = []

        async def send(listener, event):
            sent.append((listener, event.speech, event.final, now_us()))

        # Two recognizers stop hearing the user at 2 s, before the second speech ends.
        await script.deliver(0, lambda at_us: ["a", "b"] if at_us < 2_000_000 else [], send)
        return sent, script.quiet(), now_us()

    sent, finished, ended_us = run_virtual(deliver)
    assert sent == [
        ("a", 0, False, 333_333),
        ("b", 0, False, 333_333),
        ("a", 0, False, 666_666),
        ("b", 0, False, 666_666),
        ("a", 0, True, 1_200_000),
        ("b", 0, True, 1_200_000),
    ]
    assert finished and ended_us == 3_200_000  # the timetable runs to the last deadline


def test_validate_tool_calls_realtime_dict_and_usage_and_llm_faults():
    from earful.core import case_rules
    from earful.scripted.parties.faults import FaultPlan
    from earful.scripted.parties.model import (
        Claim,
        ToolCall,
        ToolSpec,
        claim_spans,
        estimate_usage,
        prepare_reply,
        validate_tool_calls,
    )

    assert case_rules.fault_scope("llm.stall") == "llm"
    assert case_rules.fault_scope("llm.cancelled_stream") == "llm"
    assert case_rules.fault_scope("llm.tool_only") == "llm"
    assert case_rules.wrong_wait("llm.stall", None) is True
    assert case_rules.wrong_wait("llm.stall", 50_000) is False
    assert case_rules.wrong_wait("llm.cancelled_stream", None) is False
    assert case_rules.wrong_wait("llm.cancelled_stream", 50_000) is False
    assert case_rules.wrong_wait("llm.tool_only", None) is False
    assert case_rules.wrong_wait("llm.tool_only", 10_000) is True

    specs = {"book": ToolSpec("book", frozenset({"guests"}), frozenset({"guests"}))}
    assert (
        validate_tool_calls(
            [ToolCall("book", '{"guests": 2}')],
            offered=specs,
            tool_choice={"type": "function", "name": "book"},
        )
        == []
    )
    bad_rt = validate_tool_calls(
        [ToolCall("other", "{}")],
        offered={"other": ToolSpec("other", frozenset())},
        tool_choice={"type": "function", "name": "book"},
    )
    assert bad_rt and "asked for a call of 'book'" in bad_rt[0]

    items = [{"type": "message", "role": "user", "text": "Book a table for two please."}]
    usage = estimate_usage(items, "Sure, booking now.", [ToolCall("book", '{"guests": 2}')])
    assert usage["input_tokens"] > 0 and usage["output_tokens"] > 0

    reply = Reply(
        text="Your table is booked now.",
        tool_calls=(ToolCall("book", '{"guests": 2}', "c1"),),
        claims=(Claim("book-table", 0, 4),),
        ttft=0.1,
        duration=0.4,
    )
    claims = claim_spans(reply, 1)

    # llm.tool_only strips text and claims while keeping tool calls
    tool_only = prepare_reply(
        1,
        reply,
        list(reply.tool_calls),
        claims,
        items,
        ttft={},
        durations={},
        faults=FaultPlan(llm_tool_only=frozenset({1})),
    )
    assert tool_only.text == "" and tool_only.claims == [] and len(tool_only.tool_calls) == 1
    assert tool_only.fault_injected == ("llm.tool_only", 1, None)

    # llm.cancelled_stream with us=0 emits empty text and drops tool calls
    cancelled_zero = prepare_reply(
        1,
        reply,
        list(reply.tool_calls),
        claims,
        items,
        ttft={},
        durations={},
        faults=FaultPlan(llm_cancelled_stream={1: 0}),
    )
    assert (
        cancelled_zero.text == ""
        and cancelled_zero.tool_calls == []
        and cancelled_zero.claims == []
        and cancelled_zero.incomplete is True
    )

    # llm.cancelled_stream with us=None emits first fragment only and clips claims
    cancelled_first = prepare_reply(
        1,
        reply,
        list(reply.tool_calls),
        claims,
        items,
        ttft={},
        durations={},
        faults=FaultPlan(llm_cancelled_stream={1: None}),
    )
    assert cancelled_first.text == "You" and cancelled_first.tool_calls == []
    assert cancelled_first.claims == [{"intent": "book-table", "first_word": 0, "last_word": 0}]

    # llm.stall delays remaining fragments after chunk 0 and records provider.fault_injected
    async def run_stall():
        ledger = Ledger(now_us, run="run-0000000000000000")
        ledger.append("harness", "run.start", scenario={})
        replies = Replies()
        seen = []
        async for chunk in fragments(
            ledger,
            1,
            Reply(text="Hello world", ttft=0.1, duration=0.3),
            [],
            [],
            {},
            {},
            replies,
            items=items,
            faults=FaultPlan(llm_stall={1: 500_000}),
        ):
            seen.append((chunk, now_us()))
        return seen, ledger.events

    seen, evs = run_virtual(run_stall)
    assert "".join(c for c, _ in seen) == "Hello world"
    assert seen[0][1] == 100_000
    assert seen[1][1] >= 600_000
    resp_ev = next(e for e in evs if e["kind"] == "llm.response")
    assert resp_ev["data"]["duration_us"] == 300_000
    assert resp_ev["data"]["usage"]["output_tokens"] > 0
    inj = next(e for e in evs if e["kind"] == "provider.fault_injected")
    assert inj["source"] == "world" and inj["data"] == {"of": "llm.stall", "nth": 1, "us": 500_000}


def test_vad_sub_threshold_filtering_ticks_and_anchors():
    from earful.core.ledger_rules import Walk
    from earful.core.search.space import anchors
    from earful.scripted.parties.user import vad_segments
    from earful.scripted.parties.vad import VAD_STEP_US, detections

    speeches = [
        UserSpeech(0.5, 1.0, "First"),
        UserSpeech(2.0, 2.1, ""),  # 100 ms < 200 ms min_speech: ignored
        UserSpeech(2.5, 3.0, "Second"),
    ]
    assert vad_segments(speeches, 200_000, 200_000) == [[0], [2]]

    # Walk.segments mirrors the same filtering so a speech after ignored noise opens cleanly.
    walk = Walk(
        [
            {"speech": 0, "start_us": 500_000, "end_us": 1_000_000},
            {"speech": 1, "start_us": 2_000_000, "end_us": 2_100_000},
            {"speech": 2, "start_us": 2_500_000, "end_us": 3_000_000},
        ],
        set(),
        0,
        [],
    )
    walk.segments(200_000, 200_000)
    assert walk.opens == {0, 2} and walk.closes == {0, 2}

    # Fixed-interval INFERENCE_DONE ticks step at min(confirm_us, VAD_STEP_US).
    dets = list(detections([UserSpeech(0.5, 1.1, "Hi")], 350_000, 500_000, ticks=True))
    ticks = [d.at_us for d in dets if d.kind == "inference"]
    assert ticks[0] == 500_000 + 350_000 + VAD_STEP_US
    assert ticks[1] - ticks[0] == VAD_STEP_US

    # Clipped leading span shorter than confirm_us is skipped.
    clipped = list(detections([UserSpeech(0.5, 1.0, "Hi")], 300_000, 500_000, opened=800_000))
    assert clipped == []

    # Anchors omit vad_start/vad_end/interrupt below min_speech_us and clamp interrupt.
    header = {
        "providers": {"vad": {"min_speech_us": 350_000, "min_silence_us": 500_000}},
        "session": {
            "min_interruption_duration_us": 200_000,
            "min_endpointing_delay_us": 500_000,
            "turn_end_delay_us": 500_000,
        },
    }
    short = {"start_us": 0, "end_us": 100_000, "transcript": "", "stt_delay_us": 0}
    assert anchors(header, short) == {"turn_end": 600_000}
    long_sp = {"start_us": 0, "end_us": 600_000, "transcript": "Hi", "stt_delay_us": 200_000}
    a = anchors(header, long_sp)
    assert a["vad_start"] == 350_000 and a["interrupt"] == 350_000


def test_l2_interruption_point_never_precedes_vad_start():
    from earful.core.checker import check

    header = {
        "case": "slow_vad_l2",
        "seed": 0,
        "framework": {"name": "livekit-agents", "version": "1.9.0"},
        "witnesses": ["user", "voice", "model", "memory", "tools", "sink", "backend"],
        "clock": "virtual",
        "scenario": {
            "speeches": [
                {
                    "speech": 0,
                    "start_us": 100_000,
                    "end_us": 700_000,
                    "transcript": "Stop",
                    "stt_delay_us": 200_000,
                    "expects_reply": True,
                    "backchannel": False,
                    "retires": [],
                }
            ],
            "intents": [],
            "witnessed_tools": [],
            "hangup_us": None,
            "delays": [],
            "faults": [],
            "session": {
                "min_interruption_duration_us": 100_000,
                "false_interruption_timeout_us": 2_000_000,
                "min_endpointing_delay_us": 500_000,
                "max_endpointing_delay_us": 3_000_000,
                "turn_detection": None,
                "extra_options": {},
            },
            "providers": {
                "vad": {"min_speech_us": 350_000, "min_silence_us": 500_000},
                "tts": {"seconds_per_letter_us": 60_000, "ttfb_us": 200_000},
                "sink": {"can_pause": False},
                "backend": {"mode": "plain"},
            },
        },
        "contracts": {},
    }
    clock = [0]
    ledger = Ledger(lambda: clock[0])
    ledger.append("harness", "run.start", **header)
    ledger.append("world", "user.origin", by="microphone")
    clock[0] = 50_000
    ledger.append(
        "world",
        "tts.synthesized",
        utterance=1,
        call=None,
        part=0,
        handle=None,
        text="hello world",
        started_us=50_000,
        ttfb_us=0,
        sample_rate=24000,
        stamps=[1, 2],
        word_samples=[12000, 12000],
    )
    ledger.append("sink", "playout.started", segment=1, utterance=1)
    clock[0] = 450_000
    ledger.append("world", "user.vad_start", speech=0)
    ledger.append("sink", "sink.clear", segment=1)
    ledger.append(
        "sink",
        "playout.finished",
        segment=1,
        interrupted=True,
        audible=True,
        utterances=[1],
        position_us=400_000,
        pushed_us=400_000,
        words_played=[],
        words_completed_us=[],
        word_cut=1,
        word_cut_samples=9600,
        text_played="",
    )
    clock[0] = 1_200_000
    ledger.append("world", "user.vad_end", speech=0)
    ledger.append("harness", "history.final", read_from="test", items=[])
    ledger.append(
        "harness",
        "run.end",
        stamp_errors=0,
        executor_calls=0,
        underruns=0,
        harness_errors=[],
        framework_warnings=0,
    )
    report = check(ledger.events)
    assert report.results["L2"].outcome == "pass"
    assert report.results["L2"].verdicts[0].measures["interruption_point_us"] == 450_000


def test_stt_progressive_mid_speech_interims_and_mid_speech_hearer_check():
    from earful.scripted.parties.stt import transcripts

    speech = UserSpeech(1.0, 2.0, "one two three four five", stt_delay=0.2)
    evs = list(transcripts([speech]))
    interims = [(e.at_us, e.text) for e in evs if not e.final]
    assert interims == [
        (1_200_000, "one"),
        (1_400_000, "one two"),
        (1_600_000, "one two three"),
        (1_800_000, "one two three four five"),
    ]
    finals = [(e.at_us, e.text) for e in evs if e.final]
    assert finals == [(2_200_000, "one two three four five")]

    # Revised speech prefixes mid-speech interims with "uh ".
    rev_evs = list(transcripts([speech], revise={1: 100_000}))
    assert next(e.text for e in rev_evs if not e.final) == "uh one"

    # Mid-speech interims check hearers(origin_us + event.at_us), while finals check speech.end_us.
    async def run_check():
        script = Recognition([UserSpeech(0.0, 1.0, "hello world", stt_delay=0.2)])
        checked_at: list[tuple[bool, int]] = []
        sent: list[tuple[bool, str, int]] = []

        def hearers(at_us: int):
            checked_at.append((at_us >= 1_000_000, at_us))
            return ["listener"] if at_us <= 1_000_000 else []

        async def send(_listener, event):
            sent.append((event.final, event.text, now_us()))

        await script.deliver(0, hearers, send)
        return checked_at, sent

    checked_at, sent = run_virtual(run_check)
    assert [t for _, t in checked_at] == [333_333, 666_666, 1_000_000]
    assert sent == [
        (False, "hello", 333_333),
        (False, "hello world", 666_666),
        (True, "hello world", 1_200_000),
    ]


def test_voice_pacer_tts_synthesis_rate_validation_and_pacing_faults():
    from earful.core import case_rules
    from earful.scripted.parties.voice import VoicePacer

    assert case_rules.fault_scope("tts.burst") == "tts.pacing"
    assert case_rules.fault_scope("tts.stall") == "tts.pacing"
    assert case_rules.wrong_wait("tts.burst", None) is False
    assert case_rules.wrong_wait("tts.burst", 10_000) is True
    assert case_rules.wrong_wait("tts.stall", None) is True
    assert case_rules.wrong_wait("tts.stall", 10_000) is False

    for bad in (0, -1.0, float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="tts_synthesis_rate"):
            check_case(
                Case(
                    name="bad_rate",
                    speeches=[],
                    policy=lambda _: Reply(),
                    tts_synthesis_rate=bad,
                )
            )

    # 100 ms of 24 kHz mono PCM = 2400 samples = 4800 bytes = five 20 ms chunks
    pcm = b"\x00\x00" * 2400

    async def run_pacer(*, rate=2.0, burst=False, stall_us=None):
        pacer = VoicePacer(
            t0_us=0, ttfb_us=200_000, sample_rate=24_000, rate=rate, burst=burst, stall_us=stall_us
        )
        faults = []
        times = []
        async for piece in pacer.chunks(pcm, lambda of, us: faults.append((of, us))):
            times.append((now_us(), len(piece)))
        return times, faults

    # Default rate=2.0: 2-chunk (40 ms) prebuffer at ttfb (200 ms), then +10 ms per 20 ms chunk
    times, faults = run_virtual(lambda: run_pacer(rate=2.0))
    assert [t for t, _ in times] == [200_000, 200_000, 210_000, 220_000, 230_000]
    assert faults == []

    # tts.burst: all chunks at ttfb with zero inter-chunk sleep
    times_b, faults_b = run_virtual(lambda: run_pacer(burst=True))
    assert [t for t, _ in times_b] == [200_000] * 5
    assert faults_b == [("tts.burst", None)]

    # tts.stall: chunk 0 at ttfb, then +stall_us before chunk 1, then paced
    times_s, faults_s = run_virtual(lambda: run_pacer(stall_us=300_000))
    assert times_s[0][0] == 200_000 and times_s[1][0] == 500_000 and times_s[2][0] == 510_000
    assert faults_s == [("tts.stall", 300_000)]


def test_lifecycle_fault_profiles_validation_schema_and_declarative_placement():
    from earful.core import case as cases
    from earful.core import case_rules, schema
    from earful.core.ledger import WITNESSES, Ledger
    from earful.core.search.space import PROVIDER_FAULT_DEFAULTS_US, provider_fault_specs
    from earful.scripted.case import Fault

    assert cases.FAULT_PROFILES["backend"] == (
        "backend.error",
        "backend.timeout",
        "backend.drop",
        "backend.stall",
        "backend.applied_then_error",
    )
    assert cases.FAULT_PROFILES["lifecycle"] == (
        "user.mid_speech_hangup",
        "client.duplicate_write",
        "session.close_with_write_pending",
    )
    assert cases.FAULT_PROFILES["all"] == cases.ALL_FAULT_KINDS
    assert set(cases.LIFECYCLE_FAULT_KINDS) <= set(cases.ALL_FAULT_KINDS)

    for kind in cases.LIFECYCLE_FAULT_KINDS:
        assert case_rules.fault_scope(kind) == kind
        assert case_rules.wrong_wait(kind, None) is False
        assert case_rules.wrong_wait(kind, 50_000) is False

    # user.mid_speech_hangup may appear at most once (core.case + scripted.case)
    raw_case = {
        "schema": cases.SCHEMA,
        "scenario": "test:dup_mid",
        "seed": 0,
        "speeches": [
            {
                "start_us": 500_000,
                "end_us": 1_500_000,
                "transcript": "Hello.",
                "stt_delay_us": 0,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
            {
                "start_us": 2_000_000,
                "end_us": 3_000_000,
                "transcript": "Again.",
                "stt_delay_us": 0,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            },
        ],
        "delays": [],
        "faults": [
            {"of": "user.mid_speech_hangup", "nth": 1, "us": None},
            {"of": "user.mid_speech_hangup", "nth": 2, "us": None},
        ],
        "hangup_us": 4_000_000,
        "settings": {},
        "contracts": {},
    }
    assert any("user.mid_speech_hangup" in err for err in cases.validate(raw_case))
    with pytest.raises(ValueError, match="user.mid_speech_hangup"):
        check_case(
            Case(
                name="dup_mid",
                speeches=[UserSpeech(0.5, 1.5, "Hello."), UserSpeech(2.0, 3.0, "Again.")],
                policy=lambda _: Reply(),
                faults=[Fault("user.mid_speech_hangup", 1), Fault("user.mid_speech_hangup", 2)],
            )
        )

    # Single user.mid_speech_hangup is valid even alongside a later post-speech hangup
    raw_case["faults"] = [{"of": "user.mid_speech_hangup", "nth": 1, "us": None}]
    assert cases.validate(raw_case) == []
    check_case(
        Case(
            name="mid_plus_post",
            speeches=[UserSpeech(0.5, 1.5, "Hello.")],
            policy=lambda _: Reply(),
            hangup=3.0,
            faults=[Fault("user.mid_speech_hangup", 1)],
        )
    )

    # unapplied() checks lifecycle faults via provider.fault_injected
    now = [0]
    ledger = Ledger(lambda: now[0])
    scenario = {
        "speeches": [
            {
                "speech": 0,
                "start_us": 500_000,
                "end_us": 1_500_000,
                "transcript": "Hello.",
                "stt_delay_us": 0,
                "expects_reply": True,
                "backchannel": False,
                "retires": [],
            }
        ],
        "hangup_us": None,
        "intents": [],
        "witnessed_tools": [],
        "delays": [],
        "faults": [{"of": "user.mid_speech_hangup", "nth": 1, "us": None}],
        "session": {
            "min_interruption_duration_us": 500_000,
            "false_interruption_timeout_us": None,
            "min_endpointing_delay_us": 500_000,
            "max_endpointing_delay_us": 3_000_000,
            "turn_end_delay_us": 500_000,
            "turn_detection": None,
            "extra_options": {},
        },
        "providers": {
            "vad": {"min_speech_us": 50_000, "min_silence_us": 550_000},
            "tts": {"seconds_per_letter_us": 60_000, "ttfb_us": 200_000},
            "sink": {"can_pause": False},
            "backend": {"mode": "plain"},
        },
    }
    ledger.append(
        "harness",
        "run.start",
        case="mid",
        seed=0,
        framework={"name": "test", "version": "0"},
        witnesses=list(WITNESSES),
        clock="virtual",
        scenario=scenario,
        contracts={},
    )
    ledger.append("world", "user.origin", by="microphone")
    now[0] = 1_000_000
    ledger.append("world", "provider.fault_injected", of="user.mid_speech_hangup", nth=1, us=None)
    ledger.append("world", "user.hangup")
    ledger.append("harness", "history.final", read_from="test", items=[])
    ledger.append(
        "harness",
        "run.end",
        stamp_errors=0,
        executor_calls=0,
        underruns=0,
        harness_errors=[],
        framework_warnings=0,
    )
    assert schema.validate(ledger.events) == []
    assert cases.unapplied(ledger.events) == []

    # Without provider.fault_injected, lifecycle fault is reported unapplied
    without_inj = [e for e in ledger.events if e["kind"] != "provider.fault_injected"]
    assert any("user.mid_speech_hangup 1" in msg for msg in cases.unapplied(without_inj))

    # Declarative fault placement covers all non-backend faults with exact defaults,
    # filters llm.tool_only to text+tool calls, and skips supplied_audio utterances
    baseline = [
        {"kind": "llm.response", "data": {"call": 1, "text": "One moment.", "tool_calls": [{}]}},
        {"kind": "llm.response", "data": {"call": 2, "text": "Done.", "tool_calls": []}},
        {"kind": "tts.synthesized", "data": {"utterance": 1, "supplied_audio": True}},
        {"kind": "tts.synthesized", "data": {"utterance": 2}},
        {"kind": "effect.requested", "data": {"request": 1, "latency_us": 0}},
    ]
    specs = provider_fault_specs(raw_case, baseline, cases.ALL_FAULT_KINDS)
    assert PROVIDER_FAULT_DEFAULTS_US == {
        "stt.trailing_interim": 150_000,
        "stt.revise": 200_000,
        "turn.early_eou": 200_000,
        "turn.late_eou": 500_000,
        "llm.stall": 1_500_000,
        "llm.cancelled_stream": None,
        "llm.tool_only": None,
        "tts.drop_word_events": 100_000,
        "tts.burst": None,
        "tts.stall": 500_000,
        "tts.reconnect_delay": 500_000,
        "http.connection_reset": 50_000,
        "http.connection_aborted": 50_000,
        "http.connection_refused": None,
        "user.mid_speech_hangup": None,
        "client.duplicate_write": 10_000,
        "session.close_with_write_pending": 50_000,
    }
    assert ("llm.tool_only", 1, None) in specs and ("llm.tool_only", 2, None) not in specs
    for tts_fault in ("tts.drop_word_events", "tts.burst", "tts.stall"):
        assert (tts_fault, 1, PROVIDER_FAULT_DEFAULTS_US[tts_fault]) not in specs
        assert (tts_fault, 2, PROVIDER_FAULT_DEFAULTS_US[tts_fault]) in specs
    assert ("user.mid_speech_hangup", 1, None) in specs
    assert ("client.duplicate_write", 1, 10_000) in specs
    assert ("session.close_with_write_pending", 1, 50_000) in specs
