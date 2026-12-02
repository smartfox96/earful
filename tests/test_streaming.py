"""Provider delivery times and the evidence left by interrupted streaming replies."""

import asyncio

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk
from livekit import rtc
from livekit.agents import llm

from earful.core.ledger import Ledger
from earful.core.schema import validate
from earful.livekit import providers, user
from earful.livekit.cases import CASES, LONG_REPLY
from earful.livekit.harness import Case, run_case
from earful.livekit.providers import (
    Replies,
    Reply,
    ScriptedLLM,
    ToolCall,
    UserSpeech,
    WorldOrigin,
)
from earful.livekit.user import ScriptedSTT
from earful.livekit.voice import StampedTTS
from earful.scripted import ceilings
from earful.scripted.clock import now_us, run_virtual
from earful.scripted.parties.voice import Synthesis


@pytest.mark.parametrize("ttft,duration", [(0.1, 0.4), (0, 0), (0.4, 0.4)])
def test_model_chunks_are_paced_and_tools_arrive_at_generation_end(ttft, duration):
    async def main():
        ledger = Ledger(now_us, run="test")
        model = ScriptedLLM(
            ledger,
            lambda items: Reply(
                text="hello world!",
                ttft=ttft,
                duration=duration,
                tool_calls=(ToolCall("lookup", "{}"),),
            ),
            [],
        )
        context = llm.ChatContext()
        context.add_message(role="user", content="Hello")
        chunks = []
        async with model.chat(chat_ctx=context) as stream:
            async for chunk in stream:
                chunks.append((now_us(), chunk.delta.content, chunk.delta.tool_calls))
        await model.aclose()
        return chunks

    chunks = run_virtual(main)
    first, last = round(ttft * 1_000_000), round(max(duration, ttft) * 1_000_000)
    assert [(at, text) for at, text, _ in chunks[:-1]] == [
        (first + (last - first) * n // 3, text)
        for n, text in enumerate(("hel", "lo ", "wor", "ld!"))
    ]
    assert chunks[-1][0] == last and chunks[-1][2][0].name == "lookup"


def test_voice_emits_complete_words_before_input_ends():
    async def main():
        ledger = Ledger(now_us, run="test")
        replies = Replies(texts={1: "hello world."})
        voice = StampedTTS(ledger, replies)
        stream = voice.stream()
        frames = []

        async def consume():
            async for audio in stream:
                frames.append((now_us(), audio.frame))

        consumer = asyncio.create_task(consume())
        stream.push_text("hel")
        await asyncio.sleep(0.1)
        assert not frames and not voice.table.words
        stream.push_text("lo ")
        await asyncio.sleep(0.3)
        assert frames and frames[0][0] == 300_000
        assert not ledger.of(kind="tts.synthesized")  # the snapshot is not complete yet
        stream.push_text("wor")
        await asyncio.sleep(0.2)
        assert [w["text"] for w in voice.table.words.values()] == ["hello"]
        stream.push_text("ld.")
        stream.end_input()
        await consumer
        await stream.aclose()
        await voice.aclose()
        return ledger.events, voice.table.words, frames

    events, words, frames = run_virtual(main)
    (event,) = events
    assert event["kind"] == "tts.synthesized"
    assert event["data"]["text"] == "hello world."
    assert event["data"]["started_us"] == 100_000
    assert event["data"]["call"] is None
    assert event["data"]["part"] == 0
    assert [word["text"] for word in words.values()] == ["hello", "world."]
    assert frames[0][0] < event["t_us"]


@pytest.mark.parametrize("cancel_at", [0.1, 0.4])
def test_cancelled_voice_records_one_prefix_and_drops_the_incomplete_word(cancel_at):
    async def main():
        ledger = Ledger(now_us, run="test")
        replies = Replies(texts={1: "First unfinished"})
        voice = StampedTTS(ledger, replies, ttfb=0.2)
        stream = voice.stream()
        frames = []

        async def consume():
            async for audio in stream:
                frames.append(audio.frame)

        consumer = asyncio.create_task(consume())
        stream.push_text("First unfinished")
        await asyncio.sleep(cancel_at)
        await stream.aclose()
        await consumer
        await voice.aclose()
        return ledger.events, frames

    (event,), frames = run_virtual(main)
    assert event["data"]["text"] == "First"
    assert event["data"]["call"] is None and event["data"]["part"] == 0
    assert len(event["data"]["stamps"]) == 1
    assert bool(frames) == (cancel_at > 0.2)


def _slow_case(**kwargs):
    return Case(
        name="streaming",
        agent=lambda: lk.Agent(instructions="Answer briefly."),
        speeches=[UserSpeech(0.5, 1.5, "Please speak.")],
        policy=lambda items: Reply(text="I a I a I a I a.", duration=4),
        **kwargs,
    )


def test_playout_overlaps_generation_and_gaps_preserve_word_times():
    result = run_case(_slow_case())
    events = result.ledger.events
    assert validate(events) == [] and result.underruns == 0
    response = next(e for e in events if e["kind"] == "llm.response")
    started = next(e for e in events if e["kind"] == "playout.started")
    (synthesized,) = [e for e in events if e["kind"] == "tts.synthesized"]
    assert started["t_us"] < response["t_us"] + response["data"]["duration_us"]
    assert started["seq"] < synthesized["seq"]
    assert len([e for e in events if e["kind"] == "playout.started"]) == 1
    assert any(e["kind"] == "playout.paused" for e in events)
    assert synthesized["data"]["call"] == response["data"]["call"]
    pauses = [e for e in events if e["kind"] == "playout.paused"]
    assert pauses  # generation is slower than the voice; silence is measured explicitly
    finished = next(e for e in events if e["kind"] == "playout.finished")["data"]
    assert finished["words_played"] == synthesized["data"]["stamps"]
    assert finished["words_completed_us"][-1] > finished["words_completed_us"][0] + 2_000_000


def test_hangup_during_generation_keeps_a_single_partial_utterance():
    result = run_case(_slow_case(hangup=3.0))
    events = result.ledger.events
    assert validate(events) == []
    (synthesized,) = [e for e in events if e["kind"] == "tts.synthesized"]
    data = synthesized["data"]
    assert data["call"] == 1 and data["part"] == 0
    assert 0 < len(data["stamps"]) < 8
    assert synthesized["t_us"] >= data["started_us"]


def test_what_is_remembered_of_a_cut_reply_does_not_depend_on_the_words_said_before_it():
    def remembered(opening):
        def policy(items):
            said = [i["text"] for i in items if i["type"] == "message" and i["role"] == "user"]
            if "menu" in said[-1]:
                return Reply(text=LONG_REPLY, ttft=0.1, duration=0.4)
            return Reply(text="Okay." if "Stop" in said[-1] else opening, ttft=0.1, duration=0.4)

        case = Case(
            name="long",
            agent=lambda: lk.Agent(instructions="Answer."),
            speeches=[
                UserSpeech(0.5, 1.5, "Hello there."),
                UserSpeech(60.0, 62.0, "Tell me about the menu."),
                UserSpeech(64.5, 65.5, "Stop."),
            ],
            policy=policy,
        )
        result = run_case(case)
        result.assert_contracts()
        history = next(e for e in result.ledger.events if e["kind"] == "history.final")
        return [
            item["text"]
            for item in history["data"]["items"]
            if item["type"] == "message" and item["interrupted"]
        ]

    few, many = remembered("Hello to you."), remembered(" ".join([LONG_REPLY] * 6))
    assert few == many and len(few) == 1


def _a_bug(*args, **kwargs):
    raise KeyError("a bug in Earful")


@pytest.mark.parametrize(
    "owner, method, provider",
    [
        (user._ScriptedVADStream, "_emit", "VAD"),
        (user._ScriptedRecognizeStream, "_send", "recognizer"),
        (providers._ScriptedLLMStream, "_chunk", "model"),
        (Synthesis, "render", "voice"),
    ],
)
def test_an_exception_inside_a_scripted_provider_makes_the_run_invalid(
    monkeypatch, owner, method, provider
):
    """The framework takes it for a provider that failed, and carries on."""
    monkeypatch.setattr(owner, method, _a_bug)
    monkeypatch.setattr(ceilings, "STALL_SECONDS", 0.2)  # a run left waiting fails here, and soon
    result = run_case(CASES["barge_in_mid_word"](), require_valid=False)
    assert result.invalid == [
        f"harness error: the scripted {provider} raised KeyError: 'a bug in Earful'"
    ]


def test_an_exception_while_a_whole_text_is_synthesized_is_recorded(monkeypatch):
    async def main():
        errors = []
        token = providers.record_errors_in(errors)
        voice = StampedTTS(Ledger(now_us, run="test"), Replies())
        monkeypatch.setattr(Synthesis, "render", _a_bug)
        with pytest.raises(Exception, match="a bug in Earful|failed"):
            async for _ in voice.synthesize("hello"):
                pass
        providers.stop_recording_errors(token)
        await voice.aclose()
        return errors

    assert run_virtual(main) == ["the scripted voice raised KeyError: 'a bug in Earful'"]


def test_a_policy_that_raises_is_recorded_once_and_as_the_policy():
    case = _slow_case()
    case.policy = _a_bug
    result = run_case(case, require_valid=False)
    assert result.invalid == ["harness error: policy raised on call 1: KeyError: 'a bug in Earful'"]


def test_the_scripted_recognizer_says_that_it_sends_interim_transcripts():
    async def declared():
        ledger = Ledger(now_us, run="test")
        return ScriptedSTT(ledger, [], WorldOrigin(ledger)).capabilities

    assert run_virtual(declared).interim_results is True
    events = run_case(CASES["barge_in_mid_word"]()).events
    heard = [e["data"] for e in events if e["kind"] == "fw.user_input_transcribed"]
    assert ("Tell me", False) in [(said["text"], said["final"]) for said in heard]


def test_a_stream_hears_the_user_only_in_the_frames_that_carried_their_voice():
    ears = user._Ears()
    assert not ears.heard(0)
    frame = user.MICROPHONE_FRAME_US
    ears.voiced = [1_000_000, 1_050_000]  # when the audio of each voiced frame began
    assert ears.heard(1_000_000) and ears.heard(1_050_000 + frame - 1)
    assert not ears.heard(999_999) and not ears.heard(1_050_000 + frame)


def test_a_stream_places_a_voiced_frame_by_the_audio_it_holds_not_by_when_it_came():
    voice, silence = user.VOICE * 4, b"\x00\x00" * 4

    async def voiced():
        async def late():
            await asyncio.sleep(1.0)  # a stalled loop sends them all at once
            for data, at_us in ((voice, 50_000), (silence, 100_000), (voice, 150_000)):
                yield rtc.AudioFrame(data, 24_000, 1, 4, userdata={user.STAMP: at_us})

        ears = user._Ears()
        await ears.listen(late())
        return ears.voiced

    assert run_virtual(voiced) == [50_000, 150_000]


def test_each_frame_of_the_microphone_names_its_50_ms_and_none_comes_while_detached():
    async def stamps():
        microphone = user.Microphone([], WorldOrigin(Ledger(now_us, run="test")))
        microphone.open()
        got = [(await microphone.__anext__()).userdata[user.STAMP]]
        microphone.on_detached()
        await asyncio.sleep(0.12)
        microphone.on_attached()
        got.append((await microphone.__anext__()).userdata[user.STAMP])
        microphone.close()
        return got

    assert run_virtual(stamps) == [0, 3 * user.MICROPHONE_FRAME_US]


def test_the_microphone_carries_the_users_voice_only_while_a_speech_lasts():
    async def voiced():
        origin = WorldOrigin(Ledger(now_us, run="test"))
        origin.t0_us = 1_000_000
        microphone = user.Microphone([UserSpeech(0.5, 1.0, "Hello.")], origin)
        frame = user.MICROPHONE_FRAME_US
        return [k for k in range(30) if microphone._voiced(1_000_000 + k * frame)]

    # The frames from 0.50 s up to the one that holds the end at 1.00 s.
    assert run_virtual(voiced) == list(range(10, 21))


def test_tts_synthesis_rate_pacing_faults_and_supplied_audio_barge_in():
    from earful.livekit import Fault, ScriptedModel

    def _make(**kwargs):
        return Case(
            "pacing",
            lambda: lk.Agent(instructions="help"),
            [UserSpeech(0.5, 1.5, "Hi.")],
            ScriptedModel().otherwise(say=LONG_REPLY),
            **kwargs,
        )

    res_default = run_case(_make())
    assert "chunk_interval_us" not in res_default.events[0]["data"]["scenario"]["providers"]["tts"]
    assert not any(e["kind"] == "playout.paused" for e in res_default.events)
    synth_default = next(e for e in res_default.events if e["kind"] == "tts.synthesized")
    play_default = next(e for e in res_default.events if e["kind"] == "playout.started")

    res_slow = run_case(_make(tts_synthesis_rate=1.0))
    assert res_slow.events[0]["data"]["scenario"]["providers"]["tts"]["chunk_interval_us"] == 20_000
    assert not any(e["kind"] == "playout.paused" for e in res_slow.events)
    synth_slow = next(e for e in res_slow.events if e["kind"] == "tts.synthesized")
    play_slow = next(e for e in res_slow.events if e["kind"] == "playout.started")
    assert play_slow["t_us"] == play_default["t_us"]
    assert synth_slow["t_us"] > synth_default["t_us"]

    res_burst = run_case(_make(faults=[Fault("tts.burst", 1)]))
    synth_burst = next(e for e in res_burst.events if e["kind"] == "tts.synthesized")
    assert synth_burst["t_us"] < synth_default["t_us"]
    assert any(
        e["kind"] == "provider.fault_injected"
        and e["source"] == "world"
        and e["data"] == {"of": "tts.burst", "nth": 1, "us": None}
        for e in res_burst.events
    )

    res_stall = run_case(_make(faults=[Fault("tts.stall", 1, 0.4)]))
    synth_stall = next(e for e in res_stall.events if e["kind"] == "tts.synthesized")
    assert synth_stall["t_us"] >= synth_default["t_us"] + 350_000
    assert any(
        e["kind"] == "provider.fault_injected"
        and e["source"] == "world"
        and e["data"] == {"of": "tts.stall", "nth": 1, "us": 400_000}
        for e in res_stall.events
    )

    class _InterruptibleRecordedGreeting(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="greet with supplied audio")

        async def on_enter(self) -> None:
            async def _frames():
                frame = rtc.AudioFrame(
                    data=b"\x00\x00" * 480,
                    sample_rate=24_000,
                    num_channels=1,
                    samples_per_channel=480,
                )
                for _ in range(300):  # 6.0 s of 20 ms frames
                    yield frame
                    await asyncio.sleep(0.02)

            self.session.say(
                "Welcome to our downtown restaurant reservation desk, please stay on the "
                "line while our host prepares your dining table.",
                audio=_frames(),
            )

    case_supplied = Case(
        "supplied_barge_in",
        _InterruptibleRecordedGreeting,
        [UserSpeech(0.25, 1.25, "Skip the intro.")],
        ScriptedModel().otherwise(say="Right away."),
    )
    res_sup = run_case(case_supplied)
    assert res_sup.report.valid
    assert res_sup.report.results["L2"].outcome == "pass"
    assert res_sup.report.results["M1"].outcome == "pass"
    assert res_sup.events[-1]["data"]["stamp_errors"] == 0
    synths = [e["data"] for e in res_sup.events if e["kind"] == "tts.synthesized"]
    assert synths[0].get("supplied_audio") is True
    playouts = [e["data"] for e in res_sup.events if e["kind"] == "playout.finished"]
    assert playouts[0]["interrupted"] is True
    assert playouts[0]["utterances"] == [synths[0]["utterance"]]
    # Interrupted at ~0.75 s into an 18-word 6.0 s clip: only ~1-3 words played, not half.
    assert 1 <= len(playouts[0]["words_played"]) <= 3


def test_sink_preserves_arrival_order_when_mixing_synthesized_and_supplied_audio():
    from earful.livekit.sink import ClockedSink
    from earful.livekit.voice import SUPPLIED_AUDIO_KEY

    async def main():
        ledger = Ledger(now_us, run="test")
        tts = StampedTTS(ledger, Replies())
        sink = ClockedSink(ledger, tts.table)
        sink.set_supplied_finalizer(tts.finalize_supplied)

        # Utterance 1 (synthesized), Utterance 2 (supplied), Utterance 3 (synthesized)
        s1 = tts._begin(None)
        pcm1 = s1.render("hello")
        s1.finish()
        rec2 = tts.begin_supplied(["welcome aboard"])
        rec2.total_samples = 4800
        rec2.exhausted = True
        s3 = tts._begin(None)
        pcm3 = s3.render("ready")
        s3.finish()

        await sink.capture_frame(rtc.AudioFrame(pcm1, 24_000, 1, len(pcm1) // 2))
        sup_frame = rtc.AudioFrame(
            b"\x00\x00" * 4800, 24_000, 1, 4800, userdata={SUPPLIED_AUDIO_KEY: (rec2.number, 4800)}
        )
        await sink.capture_frame(sup_frame)
        await sink.capture_frame(rtc.AudioFrame(pcm3, 24_000, 1, len(pcm3) // 2))
        sink.flush()
        await asyncio.sleep(2.0)
        return ledger.events, sink.stamp_errors

    events, stamp_errors = run_virtual(main)
    assert stamp_errors == 0
    finished = next(e["data"] for e in events if e["kind"] == "playout.finished")
    assert finished["utterances"] == [1, 2, 3]
    assert finished["text_played"] == "hello welcome aboard ready"
