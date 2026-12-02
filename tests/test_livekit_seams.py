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
