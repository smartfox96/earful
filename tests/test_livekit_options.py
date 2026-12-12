"""What a run on LiveKit models of the session's and the agent's options, and what it refuses."""

import copy
import re
from collections.abc import Callable
from dataclasses import asdict, fields
from typing import Any

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk

from earful.core.checker import FAIL, NOT_EXERCISED
from earful.core.ledger import Ledger, compare_view
from earful.livekit import options
from earful.livekit.cases import CASES
from earful.livekit.harness import Case, run_case
from earful.livekit.providers import ToolCall, UserSpeech, _unserved
from earful.livekit.voice import StampedTTS
from earful.scripted.model import Replies
from earful.scripted.playbook import ScriptedModel, tool_succeeded


def _case(agent=lambda: lk.Agent(instructions="t"), **fields):
    fields.setdefault("speeches", [UserSpeech(0.5, 1.5, "Hello.")])
    fields.setdefault("policy", ScriptedModel().otherwise(say="Hi."))
    return Case(name="options", scripted_turns=True, agent=agent, **fields)


def _session(result):
    return result.ledger.events[0]["data"]["scenario"]["session"]


def test_run_calls_the_cases_own_check_with_its_seed():
    class CheckedCase(Case):
        def check(self, seed=0):
            raise ValueError(f"application refused seed {seed}")

    case = CheckedCase(**vars(_case()))
    with pytest.raises(ValueError, match="application refused seed 19"):
        run_case(case, seed=19)


def test_run_result_preserves_field_order_in_repr_and_asdict():
    result = run_case(_case())
    names = [
        "case",
        "seed",
        "ledger",
        "hash",
        "versions",
        "clock",
        "stamp_errors",
        "executor_calls",
        "underruns",
        "harness_errors",
        "framework_warnings",
        "invalid",
    ]
    assert [field.name for field in fields(result)] == names
    assert list(asdict(result)) == names
    shown = repr(result)
    positions = [shown.index(f"{name}=") for name in names]
    assert positions == sorted(positions)


def test_every_option_of_the_installed_release_is_modelled_or_refused():
    session = options.PASSED.keys() | options.FROM_CASE.keys() | options.REFUSED.keys()
    agent = options.AGENT_RUN | options.AGENT_TURNS | options.AGENT_REFUSED.keys()
    assert options.session_options() - session == set(), lk.__version__
    assert options.agent_options() - agent == set(), lk.__version__


@pytest.mark.parametrize("name", sorted(options.FROM_CASE))
def test_an_option_a_case_field_sets_is_refused_in_session_kwargs(name):
    why = (
        "minimum word counts are unsupported"
        if name == "turn_handling"
        else rf"may not set '{name}': use Case\."
    )
    with pytest.raises(ValueError, match=why):
        _case(session_kwargs={name: 1}).check()


@pytest.mark.parametrize("name", sorted(options.REFUSED))
def test_an_option_earful_does_not_model_is_refused_with_why(name):
    said = f"session_kwargs {name!r} {options.REFUSED[name]}"
    with pytest.raises(ValueError, match=re.escape(said)):
        _case(session_kwargs={name: 1}).check()


def test_an_option_no_release_has_is_refused():
    with pytest.raises(ValueError, match="'speed' is not an AgentSession option Earful models"):
        _case(session_kwargs={"speed": 1.2}).check()


@pytest.mark.parametrize(("name", "value"), [("max_tool_steps", 2), ("expressive", True)])
def test_an_option_the_installed_release_does_not_take_is_refused(monkeypatch, name, value):
    taken = options.session_options() - {name}
    monkeypatch.setattr(options, "session_options", lambda: taken)
    with pytest.raises(ValueError, match=f"'{name}' is not an AgentSession option"):
        _case(session_kwargs={name: value}).check()


def test_a_case_that_turns_interruptions_off_is_run_without_them():
    case = CASES["barge_in_mid_word"]()
    case.allow_interruptions = False
    result = run_case(case)
    assert _session(result)["extra_options"] == {"allow_interruptions": False}
    assert result.report.outcome("L2") == FAIL  # the agent talks on over "Stop."
    case.contracts = {"L2": {"interruptions_allowed": False}}
    assert run_case(case).report.outcome("L2") == NOT_EXERCISED


def test_a_case_that_turns_preemptive_generation_off_asks_the_model_at_the_turn_end():
    def first_request(case):
        result = run_case(case)
        return next(e["t_us"] for e in result.events if e["kind"] == "llm.request"), result

    early, on = first_request(CASES["barge_in_mid_word"]())
    case = CASES["barge_in_mid_word"]()
    case.preemptive_generation = False
    late, off = first_request(case)
    assert _session(on)["extra_options"] == {}
    assert _session(off)["extra_options"] == {"preemptive_generation": False}
    assert early < late == 2_500_000 + _session(off)["turn_end_delay_us"]


@pytest.mark.parametrize("provider", ["stt", "vad", "llm", "tts"])
def test_an_agent_with_a_provider_of_its_own_is_refused(provider):
    case = _case(agent=lambda: lk.Agent(instructions="t", **{provider: None}))
    with pytest.raises(ValueError, match=f"^Agent sets its own {provider}, which would replace"):
        run_case(case)


@pytest.mark.parametrize(
    ("option", "value"),
    [
        (name, value)
        for name, value in (
            ("use_tts_aligned_transcript", True),
            ("mcp_servers", [object()]),
            ("tool_handling", {"async_options": {}}),
        )
        if name in options.agent_options()
    ],
)
def test_an_agent_option_earful_does_not_model_is_refused(option, value):
    case = _case(agent=lambda: lk.Agent(instructions="t", **{option: value}))
    with pytest.raises(ValueError, match=f"^Agent sets its own {option}") as caught:
        run_case(case)
    if option == "mcp_servers":
        assert str(caught.value) == (
            "Agent sets its own mcp_servers, which reaches an MCP server over the network"
        )


# The values of expressive the installed release takes: on, and its options.
_EXPRESSIVE = (
    [True, {"tts_instructions_append": "Speak warmly."}]
    if "expressive" in options.session_options()
    else []
)


def test_the_scripted_voice_declares_no_markup_so_livekit_keeps_expressive_speech_off():
    voice = StampedTTS(Ledger(lambda: 0, run="options"), Replies(texts={}))
    markup = getattr(voice, "markup", None)  # a release before 1.6 has none
    assert markup is not None or "expressive" not in options.session_options()
    assert markup is None or markup.llm_instructions() is None


def _compared(result):
    """The run's events, without the run id and the header's record of expressive."""
    view = compare_view(copy.deepcopy(result.ledger.events))
    view[0]["data"]["scenario"]["session"]["extra_options"].pop("expressive", None)
    return view


@pytest.mark.parametrize("value", _EXPRESSIVE)
def test_expressive_in_session_kwargs_is_passed_and_the_header_records_it(value):
    plain = run_case(CASES["reserve_table"]())
    case = CASES["reserve_table"]()
    case.session_kwargs = {"expressive": value}
    result = run_case(case)
    assert result.report.valid and result.report.outcomes() == plain.report.outcomes()
    assert _session(result)["extra_options"] == {"expressive": value}
    assert _compared(result) == _compared(plain)


def _host(expressive: Any = None, update: Any = None) -> Callable[[], lk.Agent]:
    given = {} if expressive is None else {"expressive": expressive}

    class Host(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="You are a restaurant host.", **given)

        async def on_enter(self) -> None:
            if update is not None:
                self.update_options(expressive=update)

    return Host


@pytest.mark.parametrize("value", _EXPRESSIVE)
@pytest.mark.parametrize("where", ["Agent", "update_options"])
def test_an_agent_that_sets_expressive_runs_as_one_that_does_not(where, value):
    case = CASES["barge_in_mid_word"]()
    case.agent = _host()
    plain = run_case(case)
    case.agent = _host(expressive=value) if where == "Agent" else _host(update=value)
    result = run_case(case)
    assert result.report.valid and result.report.outcomes() == plain.report.outcomes()
    assert result.hash == plain.hash


def _entrypoint_case(expressive: Any = None, update: Any = None) -> Case:
    reference = CASES["barge_in_mid_word"]()
    host = _host(update=update)

    async def entrypoint(ctx: lk.JobContext) -> None:
        await ctx.connect()
        given = {} if expressive is None else {"expressive": expressive}
        session: lk.AgentSession[None] = lk.AgentSession(**given)
        await session.start(host(), room=ctx.room)

    return Case(
        name="expressive_entrypoint",
        entrypoint=entrypoint,
        speeches=reference.speeches,
        policy=reference.policy,
        intents=reference.intents,
        hangup=reference.hangup,
        drain_delay=reference.drain_delay,
    )


@pytest.mark.parametrize("value", _EXPRESSIVE)
@pytest.mark.parametrize("where", ["AgentSession", "update_options"])
def test_an_entrypoint_that_sets_expressive_runs_as_one_that_does_not(where, value):
    plain = run_case(_entrypoint_case())
    given = {"expressive": value} if where == "AgentSession" else {"update": value}
    result = run_case(_entrypoint_case(**given))
    assert result.report.valid and result.report.outcomes() == plain.report.outcomes()
    assert result.hash == plain.hash


def test_mcp_servers_session_option_is_refused_without_an_entrypoint_hint():
    said = "session_kwargs 'mcp_servers' reaches an MCP server over the network"
    with pytest.raises(ValueError, match=f"^{re.escape(said)}$"):
        options.refuse_session_kwargs({"mcp_servers": [object()]})


def test_an_agent_turn_option_the_header_states_has_to_be_the_case_s():
    case = _case(agent=lambda: lk.Agent(instructions="t", min_endpointing_delay=2.0))
    said = (
        "Agent sets endpointing min_delay=2.0 and the case gives the session 0.5: "
        "set Case.min_endpointing_delay"
    )
    with pytest.raises(ValueError, match=re.escape(said)):
        run_case(case)
    case.min_endpointing_delay = 2.0
    assert _session(run_case(case))["min_endpointing_delay_us"] == 2_000_000


@pytest.mark.parametrize(
    ("turn_handling", "said"),
    [
        (
            {"endpointing": {"mode": "dynamic"}},
            "mode='dynamic', and Earful models only the session's 'fixed'",
        ),
        (
            {"interruption": {"mode": "adaptive"}},
            "mode='adaptive', and Earful models only the session's 'vad'",
        ),
        ({"interruption": {"min_duration": 0.2}}, "set Case.min_interruption_duration"),
        ({"turn_detection": "stt"}, "turn_detection='stt': Earful scripts the VAD"),
        ({"turn_detection": "manual"}, "turn_detection='manual'"),
    ],
)
def test_an_agent_turn_option_earful_does_not_model_is_refused(turn_handling, said):
    case = _case(agent=lambda: lk.Agent(instructions="t", turn_handling=turn_handling))
    with pytest.raises(ValueError, match=re.escape(said)):
        run_case(case)


@pytest.mark.parametrize("turn_detection", [None, "vad"])
def test_an_agent_that_names_the_default_turn_detection_runs_as_the_default(turn_detection):
    case = CASES["barge_in_mid_word"]()
    default = run_case(case).hash
    case.agent = lambda: lk.Agent(
        instructions="You are a restaurant host.", turn_detection=turn_detection
    )
    assert run_case(case).hash == default


def test_an_agent_sets_its_own_preemptive_generation():
    agent = lk.Agent(instructions="t", turn_handling={"preemptive_generation": {"enabled": False}})
    assert run_case(_case(agent=lambda: agent)).invalid == []


class _Books(lk.Agent):
    min_endpointing_delay = 2.0

    def __init__(self, chat_ctx):
        super().__init__(
            instructions="You book tables.",
            chat_ctx=chat_ctx,
            min_endpointing_delay=self.min_endpointing_delay,
        )


class _Greets(lk.Agent):
    then = _Books

    def __init__(self):
        super().__init__(instructions="You greet the caller.")

    @lk.function_tool
    async def transfer(self) -> lk.Agent:
        """Hand the caller to the agent that books."""
        return self.then(self.chat_ctx)


def test_an_agent_handed_over_to_is_held_to_the_same():
    model = (
        ScriptedModel()
        .when(tool_succeeded("transfer"), say="How many guests?")
        .otherwise(call=("transfer", {}))
    )
    case = _case(agent=_Greets, policy=model)
    result = run_case(case, require_valid=False)
    said = "an agent that became active during the run: _Books sets endpointing min_delay=2.0"
    assert [error for error in result.harness_errors if said in error]
    assert result.invalid

    class _BooksAsTheCaseSays(_Books):
        min_endpointing_delay = 0.5

    class _GreetsAgain(_Greets):
        then = _BooksAsTheCaseSays

    case.agent = _GreetsAgain
    assert run_case(case).harness_errors == []


@lk.function_tool
async def look_up_hours(day: str) -> str:
    """Look up the opening hours.

    Args:
        day: The day of the week
    """
    return "We open at five."


def test_a_tool_call_where_the_request_allows_none_is_a_harness_error():
    case = _case(
        agent=lambda: lk.Agent(instructions="t", tools=[look_up_hours]),
        policy=ScriptedModel().otherwise(call=("look_up_hours", {"day": "Friday"})),
        session_kwargs={"max_tool_steps": 2},
    )
    result = run_case(case, require_valid=False)
    (error,) = result.harness_errors
    assert "allowed no tool call (tool_choice='none')" in error and "max_tool_steps" in error


def _calls(*names):
    return tuple(ToolCall(name, "{}") for name in names)


_NAMED = {"type": "function", "function": {"name": "a"}}


@pytest.mark.parametrize(
    ("tool_choice", "parallel", "calls", "said"),
    [
        (None, None, (), None),
        ("auto", None, ("a", "b"), None),
        ("none", None, (), None),
        ("none", None, ("a",), "allowed no tool call"),
        ("required", None, ("a",), None),
        ("required", None, (), "required a tool call"),
        (_NAMED, None, ("a",), None),
        (_NAMED, None, ("b",), "asked for a call of 'a'"),
        (_NAMED, None, (), "asked for a call of 'a'"),
        ("auto", False, ("a",), None),
        ("auto", False, ("a", "b"), "one tool call at a time"),
    ],
)
def test_the_scripted_model_keeps_to_what_a_request_allows(tool_choice, parallel, calls, said):
    unserved = _unserved(tool_choice, parallel, _calls(*calls))
    assert (unserved is None) if said is None else (said in unserved)


def test_mid_run_update_options_with_manual_turn_detection_is_refused():
    class ManualTurns(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="t")

        async def on_enter(self) -> None:
            self.session.update_options(turn_detection="manual")

    with pytest.raises(ValueError, match="turn_detection='manual'"):
        run_case(_case(agent=ManualTurns))


def test_mid_run_update_options_with_manual_turn_detection_is_refused_in_entrypoint():
    class ManualTurns(lk.Agent):
        def __init__(self) -> None:
            super().__init__(instructions="t")

        async def on_enter(self) -> None:
            self.session.update_options(turn_detection="manual")

    async def entrypoint(ctx: lk.JobContext) -> None:
        await ctx.connect()
        session: lk.AgentSession[None] = lk.AgentSession()
        await session.start(ManualTurns(), room=ctx.room)

    case = Case(
        name="entrypoint_manual_turn_update",
        entrypoint=entrypoint,
        speeches=[UserSpeech(0.5, 1.5, "Hello.")],
        policy=ScriptedModel().otherwise(say="Hi."),
    )
    with pytest.raises(ValueError, match="turn_detection='manual'"):
        run_case(case)


def test_livekit_llm_faults_and_usage():
    from earful.livekit import Fault, tool_returned

    base = _case(
        agent=lambda: lk.Agent(instructions="t", tools=[look_up_hours]),
        policy=ScriptedModel()
        .when(tool_returned(), say="Five pm.")
        .otherwise(say="Let me check.", call=("look_up_hours", {"day": "Friday"})),
    )

    # llm.tool_only strips text and still runs the tool
    res_to = run_case(
        Case(
            name="lk_llm_tool_only",
            agent=base.agent,
            speeches=base.speeches,
            policy=base.policy,
            faults=[Fault("llm.tool_only", 1)],
        )
    )
    resps = [e["data"] for e in res_to.events if e["kind"] == "llm.response"]
    assert resps[0]["text"] == "" and len(resps[0]["tool_calls"]) == 1
    assert resps[0]["usage"]["input_tokens"] > 0 and resps[0]["usage"]["output_tokens"] > 0
    assert any(
        e["kind"] == "provider.fault_injected" and e["data"]["of"] == "llm.tool_only"
        for e in res_to.events
    )

    # llm.cancelled_stream drops tool calls and truncates text
    res_cancel = run_case(
        Case(
            name="lk_llm_cancelled",
            agent=base.agent,
            speeches=base.speeches,
            policy=base.policy,
            faults=[Fault("llm.cancelled_stream", 1)],
        )
    )
    resp_c = next(e["data"] for e in res_cancel.events if e["kind"] == "llm.response")
    assert resp_c["text"] == "Let" and resp_c["tool_calls"] == []
    assert not any(e["kind"] == "tool.called" for e in res_cancel.events)

    # llm.stall delays stream and injects provider.fault_injected
    res_stall = run_case(
        Case(
            name="lk_llm_stall",
            agent=lambda: lk.Agent(instructions="t"),
            speeches=base.speeches,
            policy=ScriptedModel().otherwise(say="Good morning."),
            faults=[Fault("llm.stall", 1, 0.4)],
        )
    )
    assert any(
        e["kind"] == "provider.fault_injected"
        and e["data"] == {"of": "llm.stall", "nth": 1, "us": 400_000}
        for e in res_stall.events
    )
