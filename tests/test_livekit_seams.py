"""Direct contract tests for every private framework touchpoint in ``earful.livekit.seams``."""

import asyncio

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk
from livekit.agents import job as lk_job
from livekit.agents import llm as lk_llm
from livekit.agents.voice import agent_activity
from livekit.agents.voice.speech_handle import SpeechHandle

from earful.livekit import seams
from earful.scripted import patches


@pytest.fixture(autouse=True)
def _in_a_run():
    """A seam changes a framework object only inside a run, which undoes it: each test is one."""
    with patches.scope():
        yield


@pytest.mark.asyncio
async def test_speech_handle_contextvar_and_item_callbacks():
    handle = SpeechHandle.create()
    assert seams.speech_handle() is None
    token = agent_activity._SpeechHandleContextVar.set(handle)
    try:
        assert seams.speech_handle() is handle
    finally:
        agent_activity._SpeechHandleContextVar.reset(token)
    assert seams.speech_handle() is None

    assert isinstance(seams.steps(handle), int)
    assert isinstance(seams.chat_items(handle), list)
    seen = []
    seams.watch_speech_items(handle, seen.append)
    msg = lk_llm.ChatMessage(role="assistant", content=["Hello."])
    handle._item_added([msg])
    assert seen == [msg]
    assert seams.chat_items(handle) == [msg]


def test_agent_private_options_and_provider_overrides():
    sentinel_llm = object()
    sentinel_detector = object()
    agent = lk.Agent(instructions="test", llm=sentinel_llm, turn_detection="vad")

    assert seams.agent_option(agent, "llm") is sentinel_llm
    for opt in ("stt", "vad", "tts"):
        seams.agent_option(agent, opt)
    try:
        seams.agent_option(agent, "tool_handling")
    except ValueError as exc:
        assert "Agent._async_tool_options" in str(exc)

    handling = seams.turn_handling(agent)
    assert isinstance(handling, dict)
    seams.set_agent_turn_detector(agent, sentinel_detector)
    assert seams.turn_handling(agent)["turn_detection"] is sentinel_detector

    seams.clear_agent_provider(agent, "llm")
    assert seams.agent_option(agent, "llm") is seams.NOT_GIVEN


@pytest.mark.asyncio
async def test_job_context_binding_and_session_interception():
    fake_ctx = object()
    with seams.bind_job_context(fake_ctx):
        assert lk_job.get_job_context() is fake_ctx
    with pytest.raises(RuntimeError):
        lk_job.get_job_context()

    orig_init = lk.AgentSession.__init__
    orig_start = lk.AgentSession.start
    calls = []

    def on_init(self, real_init, *args, **kwargs):
        calls.append("init")
        real_init(self, *args, **kwargs)

    async def on_start(self, real_start, *args, **kwargs):
        calls.append("start")

    with seams.patch_agent_session(on_init, on_start):
        session = lk.AgentSession()
        assert callable(getattr(session, "_update_activity", None))
        seams.watch_activity_updates(session, calls.append)
        assert session._update_activity is not lk.AgentSession._update_activity
    assert calls == ["init"]
    assert lk.AgentSession.__init__ is orig_init
    assert lk.AgentSession.start is orig_start


def test_chat_item_summaries_and_realtime_helpers():
    msg = lk_llm.ChatMessage(role="user", content=["Hi there."])
    s_msg = seams.summarize_item(msg)
    assert s_msg["type"] == "message" and s_msg["role"] == "user" and s_msg["text"] == "Hi there."

    fc = lk_llm.FunctionCall(call_id="c1", name="lookup", arguments="{}")
    s_fc = seams.summarize_item(fc)
    assert s_fc == {
        "type": "function_call",
        "id": fc.id,
        "name": "lookup",
        "arguments": "{}",
        "call_id": "c1",
    }

    fco = lk_llm.FunctionCallOutput(call_id="c1", name="lookup", output="ok", is_error=False)
    s_fco = seams.summarize_item(fco)
    assert s_fco["type"] == "function_call_output" and s_fco["output"] == "ok"

    sd = seams.speech_data("hello")
    assert sd.text == "hello"

    caps = seams.realtime_capabilities(
        message_truncation=True,
        turn_detection=True,
        user_transcription=True,
        auto_tool_reply_generation=True,
        audio_output=True,
        manual_function_calls=True,
        mutable_chat_context=True,
        mutable_instructions=True,
        mutable_tools=True,
        per_response_tool_choice=True,
    )
    assert caps.message_truncation is True
    tr = seams.input_transcription_completed(item_id="i1", transcript="hi", is_final=True)
    assert tr.transcript == "hi" and tr.is_final is True
    assert seams.is_realtime_model("openai/gpt-4o-realtime-preview") is True
    assert seams.is_realtime_model("openai/gpt-4o-mini") is False


def test_option_normalization_tool_specs_and_usage_seams():
    assert seams.normalize_option(seams.NOT_GIVEN) is None
    assert seams.normalize_option("required") == "required"

    @lk.function_tool
    async def check_hours(day: str, tz: str = "UTC") -> str:
        """Check hours."""
        return f"{day} {tz}"

    specs = seams.offered_tool_specs([check_hours])
    assert "check_hours" in specs
    assert specs["check_hours"].properties == frozenset({"day", "tz"})
    assert specs["check_hours"].required == frozenset({"day"})
    (schema,) = seams.openai_tool_schemas([check_hours])
    assert schema["type"] == "function"
    assert schema["function"]["name"] == "check_hours"
    assert schema["function"]["parameters"]["required"] == ["day"]

    usage = seams.completion_usage(12, 7)
    assert usage.prompt_tokens == 12
    assert usage.completion_tokens == 7
    assert usage.total_tokens == 19

    loop = asyncio.new_event_loop()
    try:
        session = lk.AgentSession(loop=loop)
        assert seams.current_agent(session) is None
    finally:
        loop.close()


def test_virtual_job_context_sdk_facing_attributes():
    import inspect

    from earful.livekit.container import VirtualJobContext

    vctx = VirtualJobContext()
    sdk_attrs = (
        "_primary_agent_session",
        "_redaction_enabled",
        "_session_host",
        "_telemetry_state",
        "_info",
    )
    for attr in sdk_attrs:
        assert hasattr(vctx, attr), f"VirtualJobContext missing {attr}"
    assert vctx._primary_agent_session is None
    assert vctx._redaction_enabled is False
    assert vctx._session_host is None
    assert vctx._telemetry_state is None
    assert vctx._info.worker_id == "AW_earful"

    job_ctx_src = inspect.getsource(lk.JobContext)
    assert "_primary_agent_session" in job_ctx_src
    assert "_info" in job_ctx_src


def test_every_exported_seam_function_is_exercised_here():
    from seam_contracts import assert_seams_exercised

    assert_seams_exercised(seams, __file__)


@pytest.mark.asyncio
async def test_agent_hooks_wrapping_and_witness_markers():
    agent = lk.Agent(instructions="Book a table.")
    assert seams.agent_hook(agent, "on_enter") == agent.on_enter
    assert seams.agent_hook(agent, "missing_hook") is None
    assert seams.is_agent_watched(agent) is False
    seams.mark_agent_watched(agent)
    assert seams.is_agent_watched(agent) is True

    async def enter():
        return "entered"

    seams.set_agent_hook(agent, "on_enter", enter)
    assert await agent.on_enter() == "entered"

    async def lookup(table: int) -> str:
        return str(table)

    assert seams.tool_name(lookup) == "lookup"
    assert seams.display_name(lookup) == "lookup"
    assert seams.hints(lookup) == {"table": int, "return": str}
    assert seams.is_witnessed(lookup) is False
    assert seams.declared_effect(lookup) is None
    effect = object()
    seams.mark_witnessed(lookup, effect)
    assert seams.is_witnessed(lookup) is True
    assert seams.declared_effect(lookup) is effect

    original = agent.update_tools
    seen = []

    def wrap(method):
        seen.append(method)

        async def wrapped(tools):
            seen.append(tools)

        return wrapped

    seams.wrap_agent_update_tools(agent, wrap)
    seams.wrap_agent_update_tools(agent, wrap)
    await agent.update_tools([lookup])
    assert seen == [original, [lookup]]


@pytest.mark.asyncio
async def test_session_methods_wrap_the_bound_original():
    session = lk.AgentSession()
    original = {
        name: getattr(session, name)
        for name in ("update_options", "aclose", "update_agent", "say", "on", "once", "off")
    }
    called = []

    def wrap(method):
        def replacement():
            called.append(method)

        return replacement

    seams.wrap_session_update_options(session, wrap)
    seams.wrap_session_aclose(session, wrap)
    seams.wrap_session_update_agent(session, wrap)
    seams.wrap_session_say(session, wrap)
    seams.wrap_session_events(session, wrap, wrap)
    for name in original:
        getattr(session, name)()
    assert called == list(original.values())


@pytest.mark.asyncio
async def test_tool_call_and_chat_items():
    message = lk_llm.ChatMessage(role="assistant", content=["Ready."], extra={"trace": 3})
    assert seams.item_id(message) == message.id
    assert seams.item_extra(message) == {"trace": 3}
    call = lk_llm.FunctionCall(name="lookup", call_id="call-7", arguments="{}")
    context = lk.RunContext(
        session=lk.AgentSession(), speech_handle=SpeechHandle.create(), function_call=call
    )
    assert seams.function_call(context) is call
    assert seams.called_name(call) == "lookup"
    assert seams.call_id(call) == "call-7"
    assert seams.reply_required(message) is None

    # SDK speech handles can also carry app-provided markers.
    class Reply:
        reply_required = False

    assert seams.reply_required(Reply()) is False
    assert seams.unwrap_tool_result("plain") == "plain"
    if hasattr(lk_llm, "ToolResult"):
        wrapped = lk_llm.ToolResult(output="table-9", reply_required=False)
        assert seams.unwrap_tool_result(wrapped) == "table-9"
        assert seams.reply_required(wrapped) is False

    @lk.function_tool
    async def check_table() -> str:
        """Check table."""
        return "ok"

    assert seams.tool_on_duplicate(check_table) in (None, "allow")

    seen_updates: list[str] = []

    async def _refuse(*_a, **_kw):
        seen_updates.append("refused")

    with seams.guard_context_update(context, _refuse):
        if hasattr(lk.RunContext, "update"):
            await context.update("working")
            assert seen_updates == ["refused"]
    with seams.guard_context_update(None, _refuse):
        pass


def test_room_requests_and_close_reason():
    from livekit import api
    from livekit.agents.voice.events import CloseReason

    request = api.RoomParticipantIdentity(room="booking", identity="guest")
    assert seams.request_room(request, "fallback") == "booking"
    assert seams.request_room(api.DeleteRoomRequest(), "fallback") == "fallback"
    assert seams.request_identity(request) == "guest"
    transfer = api.TransferSIPParticipantRequest(
        room_name="booking", participant_identity="guest", transfer_to="tel:+15550101"
    )
    assert seams.sip_transfer_fields(transfer) == {
        "room": "booking",
        "participant": "guest",
        "transfer_to": "tel:+15550101",
    }
    assert seams.close_reason(CloseReason.USER_INITIATED) == "user_initiated"
    assert seams.close_reason("custom") == "custom"


@pytest.mark.asyncio
async def test_stream_seams_on_livekit_streams():
    from contextlib import AsyncExitStack
    from types import SimpleNamespace

    from livekit import rtc
    from livekit.agents import stt, tts, vad

    class VADStream(vad.VADStream):
        async def _main_task(self):
            await asyncio.Future()

    class RecognizeStream(stt.RecognizeStream):
        async def _run(self):
            await asyncio.Future()

    class LLMStream(lk_llm.LLMStream):
        async def _run(self):
            await asyncio.Future()

    class ChunkedStream(tts.ChunkedStream):
        async def _run(self, output_emitter):
            await asyncio.Future()

    class SynthesizeStream(tts.SynthesizeStream):
        async def _run(self, output_emitter):
            await asyncio.Future()

    class Voice(tts.TTS):
        def synthesize(self, text, **kwargs):
            raise AssertionError("the seam test drives its own streams")

    detector, recognizer = object(), object()
    voice = Voice(
        capabilities=tts.TTSCapabilities(streaming=True), sample_rate=16000, num_channels=1
    )
    model = SimpleNamespace(model="gpt-menu")
    options = seams.DEFAULT_API_CONNECT_OPTIONS
    async with AsyncExitStack() as stack:
        detect = VADStream(detector)
        stack.push_async_callback(detect.aclose)
        recognize = RecognizeStream(stt=recognizer, conn_options=options)
        stack.push_async_callback(recognize.aclose)
        think = LLMStream(model, chat_ctx=lk_llm.ChatContext(), tools=[], conn_options=options)
        stack.push_async_callback(think.aclose)
        say = ChunkedStream(tts=voice, input_text="Table for six", conn_options=options)
        stack.push_async_callback(say.aclose)
        stream = SynthesizeStream(tts=voice, conn_options=options)
        stack.push_async_callback(stream.aclose)
        assert seams.vad_of(detect) is detector
        assert seams.recognizer_of(recognize) is recognizer
        assert seams.model_of(think) is model
        assert seams.provider_model(model) == "gpt-menu"
        assert seams.provider_model(detector) is None
        assert seams.voice_of(say) is voice
        assert seams.input_text(say) == "Table for six"

        audio = rtc.AudioFrame.create(16000, 1, 320)
        detect.push_frame(audio)
        assert seams.stream_input(detect).recv_nowait() is audio
        event = stt.SpeechEvent(type=stt.SpeechEventType.START_OF_SPEECH)
        seams.send_event(recognize, event)
        assert await anext(recognize) is event
        seams.mark_started(stream)
        assert stream._started_time > 0


@pytest.mark.asyncio
async def test_audio_sink_accepts_supplied_finalizer():
    from earful.core.ledger import Ledger
    from earful.livekit.sink import ClockedSink
    from earful.scripted.voice import StampTable

    sink = ClockedSink(Ledger(lambda: 0), StampTable(16000))

    def finalize(number):
        return [number], [320]

    seams.set_supplied_finalizer(sink, finalize)
    assert sink._finalize_supplied(4) == ([4], [320])
    sync = seams.make_synchronizer(sink, None, seconds_per_letter=0.06)
    try:
        assert sync._opts.hyphenate_word("booked.") == ["x"] * 6
        assert sync._opts.hyphenate_word("   ") == []
    finally:
        await sync.aclose()


def test_job_executor_track_and_rpc_data():
    from types import SimpleNamespace

    assert seams.default_executor_type() is lk.JobExecutorType.PROCESS
    assert seams.track_name(SimpleNamespace(name="ambient", sid="TR_7")) == "ambient"
    assert seams.track_name(SimpleNamespace(sid="TR_7")) == "TR_7"
    data = seams.rpc_invocation("greet", "hello", "guest", "req", 2.5)
    assert (data.payload, data.caller_identity, data.request_id, data.response_timeout) == (
        "hello",
        "guest",
        "req",
        2.5,
    )
    if hasattr(data, "method"):
        assert data.method == "greet"


@pytest.mark.asyncio
async def test_upgrade_session_installs_model_and_turn_options():
    session = lk.AgentSession()
    model = object()
    interruption = {**session.options.interruption, "mode": "vad"}
    seams.upgrade_session_to_realtime(session, model, interruption)
    assert session.llm is model and session.vad is session.stt is session.tts is None
    assert session.options.turn_handling["turn_detection"] == "realtime_llm"
    assert session.options.interruption == interruption
    if hasattr(session, "_turn_detection"):
        assert session._turn_detection == "realtime_llm"


def test_room_and_sip_requests_carry_their_fields():
    deleting = seams.delete_room_request("earful-room")
    assert seams.request_room(deleting, "other") == "earful-room"
    moving = seams.sip_transfer_request("earful-room", "caller", "tel:+15550100", True)
    assert seams.sip_transfer_fields(moving) == {
        "room": "earful-room",
        "participant": "caller",
        "transfer_to": "tel:+15550100",
    }
    assert moving.play_dialtone is True


@pytest.mark.asyncio
async def test_bind_http_context_opens_and_closes_livekits_shared_session():
    from types import SimpleNamespace

    from livekit.agents.utils import http_context

    async with seams.bind_http_context():
        session = http_context.http_session()
        assert not session.closed
    assert session.closed

    assert seams.realtime_turn_detection(SimpleNamespace()) is None
    direct = SimpleNamespace(turn_detection={"type": "semantic_vad", "eagerness": "high"})
    assert seams.realtime_turn_detection(direct) == {"type": "semantic_vad", "eagerness": "high"}
    nested = SimpleNamespace(_opts=SimpleNamespace(turn_detection={"type": "semantic_vad"}))
    assert seams.realtime_turn_detection(nested) == {"type": "semantic_vad"}


@pytest.mark.asyncio
async def test_pre_101_seams_toolsets_server_bap_tagger_and_update_options():
    from livekit import rtc

    @lk.function_tool
    async def greet() -> str:
        """Greet."""
        return "hi"

    assert callable(seams.tool_func(greet))
    assert seams.tool_instance(greet) is None
    assert seams.is_tool_result("plain") is False
    if hasattr(lk_llm, "ToolResult"):
        assert seams.is_tool_result(lk_llm.ToolResult(output="ok")) is True

    if hasattr(lk_llm, "Toolset"):
        ts = lk_llm.Toolset(id="custom", tools=[greet])
        assert seams.is_toolset(ts) is True
        assert seams.toolset_refusal(ts) is None
        seams.replace_toolset_tools(ts, [greet])
        assert list(ts.tools) == [greet]

        class FakeMCPToolset(lk_llm.Toolset):
            pass

        FakeMCPToolset.__name__ = "MCPToolset"
        assert seams.toolset_refusal(FakeMCPToolset(id="mcp")) is not None

    assert seams.is_builtin_cancellable_tool(greet) is False
    with seams.patch_builtin_cancellable_tools(lambda t: t):
        pass

    assert seams.client_initiated_reason() == rtc.DisconnectReason.CLIENT_INITIATED
    assert seams.participant_kind("standard") == 0
    assert seams.participant_kind("sip") == 3
    assert seams.participant_kind("agent") == 4

    tagger = seams.make_tagger()
    tagger.success("ok")
    assert tagger.outcome == "success"

    server = lk.AgentServer()

    def setup(proc):
        _ = proc

    async def entry(ctx):
        _ = ctx

    server.setup_fnc = setup
    server.rtc_session()(entry)
    assert seams.is_server_or_options(server) is True
    assert seams.unwrap_entrypoint_target(server) == (entry, setup)
    assert seams.find_module_prewarm(entry) is None

    with seams.patch_background_audio():
        if hasattr(lk, "BackgroundAudioPlayer"):
            bap = lk.BackgroundAudioPlayer()
            await bap.start(room=None)
            handle = bap.play("click")
            assert handle.done() is True
            await bap.aclose()

    with seams.stub_silero_vad():
        pass

    with seams.skip_turn_detector_languages():
        pass

    agent = lk.Agent(instructions="test")
    seams.wrap_agent_update_options(agent, lambda orig: orig)
