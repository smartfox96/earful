"""Regression tests for pre-1.0.1 LiveKit adapter audit fixes (Workstream 4)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Annotated, Any

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk
from livekit import rtc
from livekit.agents import llm as lk_llm

from earful.core.search import CaseRefused
from earful.livekit import (
    Case,
    Intent,
    ScriptedModel,
    ToolCall,
    Turn,
    UserSpeech,
    effect_tool,
    run_case,
    seams,
    tool_failed,
    tool_succeeded,
    tools,
    user_said,
)
from earful.livekit.scaffold import scaffold


def test_toolset_support_and_mcp_async_toolset_refusal():
    called: list[str] = []

    @lk.function_tool
    async def lookup_status(order_id: str) -> str:
        """Look up order status."""
        called.append(order_id)
        return f"shipped:{order_id}"

    class CustomToolset(lk_llm.Toolset):
        def __init__(self) -> None:
            super().__init__(id="orders", tools=[lookup_status])

    class ToolsetAgent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Check orders.", tools=[CustomToolset()])

    model = (
        ScriptedModel()
        .when(tool_succeeded("lookup_status"), say="Order A1 shipped.")
        .when(user_said("status"), call=ToolCall("lookup_status", '{"order_id": "A1"}'))
        .otherwise(say="Order A1 shipped.")
    )
    res = run_case(
        Case(
            name="custom-toolset",
            agent=ToolsetAgent,
            speeches=[UserSpeech(0.5, 1.5, "Check status")],
            policy=model,
        )
    )
    assert not res.invalid, res.invalid
    assert called == ["A1"]
    assert any(
        ev["kind"] == "tool.called" and ev["data"]["name"] == "lookup_status"
        for ev in res.ledger.events
    )

    # MCPToolset is refused with actionable guidance.
    class MCPToolset(lk_llm.Toolset):
        pass

    class McpAgent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="MCP", tools=[MCPToolset(id="mcp")])

    with pytest.raises(CaseRefused, match="MCP"):
        run_case(
            Case(
                name="mcp-refused",
                agent=McpAgent,
                speeches=[UserSpeech(0.5, 1.0, "Hi")],
                policy=ScriptedModel().otherwise(say="Hi"),
            )
        )

    # AsyncToolset (1.9+) is refused cleanly.
    try:
        from livekit.agents.llm.async_toolset import AsyncToolset
    except ImportError:
        AsyncToolset = None
    if AsyncToolset is not None:

        class AsyncAgent(lk.Agent):
            def __init__(self) -> None:
                super().__init__(
                    instructions="Async", tools=[AsyncToolset(id="bg", tools=[lookup_status])]
                )

        with pytest.raises(CaseRefused, match="AsyncToolset"):
            run_case(
                Case(
                    name="async-toolset-refused",
                    agent=AsyncAgent,
                    speeches=[UserSpeech(0.5, 1.0, "Hi")],
                    policy=ScriptedModel().otherwise(say="Hi"),
                )
            )


def test_end_call_tool_and_cancellable_tool_flag_on_1_9():
    try:
        from livekit.agents.beta.tools import EndCallTool
    except ImportError:
        EndCallTool = None

    if EndCallTool is not None:

        async def entry(ctx: lk.JobContext) -> None:
            session: lk.AgentSession[Any] = lk.AgentSession()
            agent = lk.Agent(instructions="End calls.", tools=[EndCallTool()])
            await session.start(agent=agent, room=ctx.room)

        model = (
            ScriptedModel()
            .when(tool_succeeded("end_call"), say="Goodbye.")
            .when(user_said("bye"), call=ToolCall("end_call", "{}"))
            .otherwise(say="Goodbye.")
        )
        res = run_case(
            Case(
                name="end-call-tool",
                entrypoint=entry,
                speeches=[Turn("bye")],
                policy=model,
            )
        )
        assert not res.invalid, res.invalid
        assert any(
            ev["kind"] == "tool.called" and ev["data"]["name"] == "end_call"
            for ev in res.ledger.events
        )

    tool_flag = getattr(lk_llm, "ToolFlag", None)
    if tool_flag is not None and hasattr(tool_flag, "CANCELLABLE"):

        @lk.function_tool(flags=tool_flag.CANCELLABLE)
        async def slow_lookup(query: str) -> str:
            """Slow lookup."""
            return f"result:{query}"

        class CancellableAgent(lk.Agent):
            def __init__(self) -> None:
                super().__init__(instructions="Lookup", tools=[slow_lookup])

        res = run_case(
            Case(
                name="cancellable-flag",
                agent=CancellableAgent,
                speeches=[UserSpeech(0.5, 1.2, "find it")],
                policy=ScriptedModel()
                .when(tool_succeeded("slow_lookup"), say="Found x.")
                .when(user_said("find"), call=ToolCall("slow_lookup", '{"query": "x"}'))
                .otherwise(say="Found x."),
            )
        )
        assert not res.invalid, res.invalid
        assert not res.harness_errors


def test_background_audio_player_record_kwarg_and_room_lifecycle():
    seen: dict[str, Any] = {}

    async def entry(ctx: Any) -> None:
        seen["worker_id"] = ctx.worker_id
        seen["job_attrs"] = ctx.job.attributes
        ctx.tagger.add("env:test")
        seen["tags"] = ctx.tagger.tags

        participant = await ctx.wait_for_participant(
            kind=rtc.ParticipantKind.Value("PARTICIPANT_KIND_SIP")
        )
        seen["caller_kind"] = participant.kind
        seen["caller_meta"] = participant.metadata
        seen["room_meta"] = ctx.room.metadata
        seen["connected_after_wait"] = ctx.room.isconnected()
        await ctx.room.local_participant.publish_dtmf(code=1, digit="1")
        seen["dtmf"] = list(ctx.room.published_dtmf)

        disconnected_peers: list[str] = []
        ctx.room.on("participant_disconnected", lambda p: disconnected_peers.append(p.identity))
        seen["disconnected_peers"] = disconnected_peers

        bap = lk.BackgroundAudioPlayer()
        session: lk.AgentSession[Any] = lk.AgentSession()
        await session.start(agent=lk.Agent(instructions="Hi"), room=ctx.room, record=True)
        seen["primary_session"] = ctx.primary_session is session
        await bap.start(room=ctx.room, agent_session=session)
        handle = bap.play("click")
        await handle
        await bap.aclose()

    res = run_case(
        Case(
            name="bap-room-sip-hangup",
            entrypoint=entry,
            room_metadata='{"tier":"vip"}',
            participant_metadata='{"plan":"pro"}',
            participant_attributes={"sip.callID": "SC_123"},
            speeches=[UserSpeech(0.5, 1.5, "Hello")],
            hangup=4.0,
            policy=ScriptedModel().otherwise(say="Welcome aboard."),
        )
    )
    assert not res.invalid, res.invalid
    assert seen["worker_id"] == "AW_earful"
    assert seen["job_attrs"] == {}
    assert "env:test" in seen["tags"]
    assert seen["caller_kind"] == rtc.ParticipantKind.Value("PARTICIPANT_KIND_SIP")
    assert seen["caller_meta"] == '{"plan":"pro"}'
    assert seen["room_meta"] == '{"tier":"vip"}'
    assert seen["connected_after_wait"] is True
    assert seen["dtmf"] == [{"code": 1, "digit": "1"}]
    assert seen["primary_session"] is True
    assert seen["disconnected_peers"] == ["caller"]


def test_agent_server_prewarm_and_scaffold_detection(tmp_path: Path):
    server = lk.AgentServer()
    prewarm_ran: list[bool] = []

    def setup(proc: Any) -> None:
        prewarm_ran.append(True)
        proc.userdata["ready"] = "yes"

    server.setup_fnc = setup

    @server.rtc_session()
    async def session_entry(ctx: lk.JobContext) -> None:
        assert ctx.proc.userdata["ready"] == "yes"
        session: lk.AgentSession[Any] = lk.AgentSession()
        await session.start(agent=lk.Agent(instructions="Hello"), room=ctx.room)

    res = run_case(
        Case(
            name="agent-server-entry",
            entrypoint=server,
            speeches=[UserSpeech(0.5, 1.2, "Hi")],
            policy=ScriptedModel().otherwise(say="Ready."),
        )
    )
    assert not res.invalid, res.invalid
    assert prewarm_ran == [True]

    # Scaffolding an @server.rtc_session() function detects module-level server.setup_fnc.
    app_file = tmp_path / "srv_app.py"
    app_file.write_text(
        "import livekit.agents as lk\n"
        "server = lk.AgentServer()\n"
        "def prewarm(proc):\n"
        "    proc.userdata['vad'] = 'loaded'\n"
        "server.setup_fnc = prewarm\n"
        "@server.rtc_session()\n"
        "async def my_agent(ctx: lk.JobContext):\n"
        "    assert ctx.proc.userdata['vad'] == 'loaded'\n"
        "    session = lk.AgentSession()\n"
        "    await session.start(agent=lk.Agent(instructions='Hi'), room=ctx.room)\n"
    )
    made = scaffold(f"{app_file}:my_agent", directory=tmp_path)
    assert "prewarm=prewarm" in made.source

    made_srv = scaffold(f"{app_file}:server", directory=tmp_path)
    assert "entrypoint=server" in made_srv.source


def test_virtual_env_active_in_agent_mode():
    observed_env: list[str | None] = []

    class EnvAgent(lk.Agent):
        def __init__(self) -> None:
            observed_env.append(os.environ.get("OPENAI_API_KEY"))
            super().__init__(instructions="Env")

    res = run_case(
        Case(
            name="agent-virtual-env",
            agent=EnvAgent,
            speeches=[UserSpeech(0.5, 1.0, "Hi")],
            policy=ScriptedModel().otherwise(say="Hi"),
        )
    )
    assert not res.invalid, res.invalid
    assert observed_env == ["sk-earful-virtual"]


def test_entrypoint_refusals_and_agent_update_options():
    # turn_detection="manual" refused on session and agent.
    async def manual_entry(ctx: lk.JobContext) -> None:
        session: lk.AgentSession[Any] = lk.AgentSession(turn_detection="manual")
        await session.start(agent=lk.Agent(instructions="Manual"), room=ctx.room)

    with pytest.raises(CaseRefused, match="manual"):
        run_case(
            Case(
                name="manual-td",
                entrypoint=manual_entry,
                speeches=[Turn("Hi")],
                policy=ScriptedModel().otherwise(say="Hi"),
            )
        )

    # Session-level refused option in entrypoint mode.
    async def aligned_entry(ctx: lk.JobContext) -> None:
        session: lk.AgentSession[Any] = lk.AgentSession(use_tts_aligned_transcript=True)
        await session.start(agent=lk.Agent(instructions="Aligned"), room=ctx.room)

    with pytest.raises(CaseRefused, match="use_tts_aligned_transcript"):
        run_case(
            Case(
                name="aligned-refused",
                entrypoint=aligned_entry,
                speeches=[Turn("Hi")],
                policy=ScriptedModel().otherwise(say="Hi"),
            )
        )

    # Agent.update_options on 1.8+/1.9+: records substitution and refuses expressive=True.
    if hasattr(lk.Agent, "update_options"):

        class DynamicAgent(lk.Agent):
            def __init__(self) -> None:
                super().__init__(instructions="Dynamic")

            async def on_enter(self) -> None:
                self.update_options(tts="cartesia/sonic-2")

        async def dyn_entry(ctx: lk.JobContext) -> None:
            session: lk.AgentSession[Any] = lk.AgentSession()
            await session.start(agent=DynamicAgent(), room=ctx.room)

        res = run_case(
            Case(
                name="agent-update-options",
                entrypoint=dyn_entry,
                speeches=[Turn("Hi")],
                policy=ScriptedModel().otherwise(say="Ok."),
            )
        )
        assert not res.invalid, res.invalid
        assert any(
            ev["kind"] == "app.config_changed"
            and "DynamicAgent.tts" in ev["data"].get("substituted", {})
            for ev in res.ledger.events
        )


def test_tool_result_base_exception_stacked_effect_tool_and_cjk_sync():
    # Exact ToolResult semantics.
    tool_result_cls = getattr(lk_llm, "ToolResult", None)
    if tool_result_cls is not None:
        next_agent = lk.Agent(instructions="Next")
        assert tools.hands_over(tool_result_cls(output=next_agent)) is False
        assert tools.model_text(tool_result_cls(output=next_agent)) is None
        assert tools.model_text([tool_result_cls(output="x")]) is None
        assert (
            tools.hands_over((next_agent, tool_result_cls(output="ok", reply_required=False)))
            is True
        )
        assert (
            tools.expects_reply((next_agent, tool_result_cls(output="ok", reply_required=False)))
            is False
        )

    assert tools._is_run_context(lk.RunContext | None) is True
    assert tools._is_run_context(Annotated[lk.RunContext, "meta"]) is True
    assert tools._is_run_context(Annotated[lk.RunContext | None, "meta"]) is True
    assert tools._is_run_context(str) is False

    # @effect_tool stacked above @lk.function_tool on an Agent method.
    class BookingAgent(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="Book")

        @effect_tool("book", key=lambda a: str(a["table"]))
        @lk.function_tool
        async def book_table(self, table: int, ctx: lk.RunContext) -> str:
            """Book a table."""
            _ = ctx
            return f"booked {table}"

        @lk.function_tool
        async def failing_return(self) -> Any:
            """Return a ToolError."""
            return lk.ToolError("bad input")

    res = run_case(
        Case(
            name="stacked-effect-and-returned-exc",
            agent=BookingAgent,
            intents=[Intent("book", authorized=1)],
            speeches=[UserSpeech(0.5, 1.5, "Book 4")],
            policy=ScriptedModel()
            .when(tool_succeeded("book_table"), say="Table 4 booked.")
            .when(user_said("Book"), call=ToolCall("book_table", '{"table": 4}'))
            .otherwise(say="Table 4 booked."),
        )
    )
    assert not res.invalid, res.invalid
    assert any(
        ev["kind"] == "effect.committed" and ev["data"]["intent"] == "book"
        for ev in res.ledger.events
    )

    # Returned BaseException recorded as tool.raised.
    res_err = run_case(
        Case(
            name="returned-tool-error",
            agent=BookingAgent,
            speeches=[UserSpeech(0.5, 1.5, "Fail")],
            policy=ScriptedModel()
            .when(tool_failed("failing_return"), say="Sorry about that.")
            .when(user_said("Fail"), call=ToolCall("failing_return", "{}"))
            .otherwise(say="Sorry about that."),
        )
    )
    assert not res_err.invalid, res_err.invalid
    assert any(
        ev["kind"] == "tool.raised" and ev["data"]["error"] == "ToolError"
        for ev in res_err.ledger.events
    )

    # CJK standalone punctuation produces 0 syllables in make_synchronizer.
    from earful.core.ledger import Ledger
    from earful.livekit.sink import ClockedSink
    from earful.scripted.voice import StampTable

    async def _check_cjk_sync() -> None:
        sink = ClockedSink(Ledger(lambda: 0), StampTable(16000))
        sync = seams.make_synchronizer(sink, None, seconds_per_letter=0.06)
        try:
            assert sync._opts.hyphenate_word("。") == []
            assert sync._opts.hyphenate_word("你好") == ["x", "x"]
        finally:
            await sync.aclose()

    asyncio.run(_check_cjk_sync())
