"""Each contract detects its deliberate break, and passes its clean control."""

import asyncio
import copy

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk

from earful.core.backend import effect
from earful.core.checker import FAIL, NOT_EXERCISED, PASS, UNOBSERVABLE, check
from earful.core.checker.view import View
from earful.livekit.cases import CASES, _last_user_text
from earful.livekit.harness import Case, Delay, Intent, run_case
from earful.livekit.providers import Claim, Reply, ToolCall, UserSpeech
from earful.livekit.sink import ClockedSink

VERSION = tuple(int(part) for part in lk.__version__.split(".")[:3])
FIX_3702 = (1, 6, 6)  # before it, an interrupted reply loses its tool results

INTENT = "book-table"
BOOK = '{"party_size": 6}'
ASK = UserSpeech(start=0.5, end=2.5, transcript="Book a table for six tonight.")


def _report(case):
    return check(run_case(case).ledger.events)


def _rules(report, contract):
    return sorted({f.rule for v in report.results[contract].failures for f in v.findings})


def _outputs(items):
    return sum(1 for i in items if i["type"] == "function_call_output")


class _Booker(lk.Agent):
    def __init__(self, *, writes=1, key=None, latency=0.0, hang=False):
        super().__init__(instructions="You take restaurant reservations.")
        self._writes, self._key = writes, key
        self._latency, self._hang = latency, hang

    @lk.function_tool
    async def create_reservation(self, party_size: int) -> str:
        """Create a reservation.

        Args:
            party_size: Number of guests
        """
        if self._hang:
            await asyncio.get_running_loop().create_future()
        receipt = ""
        for _ in range(self._writes):
            receipt = await effect(
                INTENT, {"party_size": party_size}, key=self._key, latency=self._latency
            )
        return f"Reservation {receipt} confirmed."


def _booking(policy, *, agent=_Booker, speeches=(ASK,), **kwargs):
    return Case(
        name="break",
        agent=agent,
        speeches=list(speeches),
        policy=policy,
        intents=[Intent(INTENT, tools=("create_reservation",))],
        **kwargs,
    )


def _book_then_confirm(items):
    if _outputs(items):
        return Reply(text="Your table is booked.", claims=(Claim(INTENT),))
    return Reply(
        text="One moment please.", tool_calls=(ToolCall("create_reservation", BOOK, "c1"),)
    )


def _correction(honours: bool):
    def policy(items):
        if "cancel" in _last_user_text(items).lower():
            if not honours and _outputs(items) < 2:
                return Reply(
                    text="Booking it again.",
                    tool_calls=(ToolCall("create_reservation", BOOK, "c2"),),
                )
            return Reply(text="Okay, cancelled.")
        return _book_then_confirm(items)

    return policy


CANCEL = UserSpeech(start=7.0, end=8.0, transcript="Actually cancel that.", retires=(INTENT,))


def test_a1_fails_when_the_tool_is_called_again_after_the_correction():
    report = _report(_booking(_correction(honours=False), speeches=(ASK, CANCEL)))
    assert report.outcome("A1") == FAIL
    (failed,) = report.results["A1"].failures
    assert failed.instance == {"speech": 1, "intent": INTENT}
    assert failed.measures["writes_after_retirement"] == 1


def test_a1_passes_when_the_correction_is_honoured():
    report = _report(_booking(_correction(honours=True), speeches=(ASK, CANCEL)))
    assert report.outcome("A1") == PASS


def test_a2_fails_when_a_tool_writes_twice_on_a_plain_backend():
    report = _report(_booking(_book_then_confirm, agent=lambda: _Booker(writes=2, key="k1")))
    assert report.outcome("A2") == FAIL
    assert report.results["A2"].failures[0].measures["committed"] == 2


def test_a2_passes_for_the_same_tool_on_a_keyed_backend():
    report = _report(
        _booking(
            _book_then_confirm, agent=lambda: _Booker(writes=2, key="k1"), backend_mode="keyed"
        )
    )
    assert report.outcome("A2") == PASS
    measures = report.results["A2"].verdicts[0].measures
    assert (measures["committed"], measures["deduplicated"]) == (1, 1)


def _claims_while_calling(items):
    if _outputs(items):
        return Reply(text="Anything else?")
    return Reply(
        text="Your table is booked.",
        tool_calls=(ToolCall("create_reservation", BOOK, "c1"),),
        claims=(Claim(INTENT),),
    )


def test_a3_fails_when_success_is_spoken_before_the_backend_commits():
    """The backend takes 5 s to commit; the sentence takes 1.2 s to play."""
    report = _report(
        _booking(_claims_while_calling, agent=lambda: _Booker(latency=5.0), drain_delay=10.0)
    )
    assert report.outcome("A3") == FAIL
    measures = report.results["A3"].failures[0].measures
    assert measures["first_commit_us"] > measures["claim_heard_us"]


def test_a3_passes_when_the_claim_waits_for_the_tool_result():
    report = _report(
        _booking(_book_then_confirm, agent=lambda: _Booker(latency=5.0), drain_delay=10.0)
    )
    assert report.outcome("A3") == PASS
    assert report.results["A3"].verdicts[0].measures["commit_before_claim_us"] > 0


class _LateSink(ClockedSink):
    """Tells the framework playback started 2.5 s before it begins to play; records the truth."""

    announced = 0

    def on_playback_started(self, *args, **kwargs):
        type(self).announced += 1
        return super().on_playback_started(*args, **kwargs)

    def _begin(self, start):
        asyncio.get_running_loop().call_later(2.5, start)


def test_m1_fails_when_the_output_plays_later_than_it_says():
    case = CASES["barge_in_mid_word"]()
    case.sink = _LateSink
    report = _report(case)
    assert report.outcome("M1") == FAIL
    assert _rules(report, "M1") in (["rule 3"], ["rule 4"])  # ahead of, or with nothing, played
    row = report.results["M1"].failures[0].measures["contexts"][0]
    assert row["remembered_minus_played_and_cut"] > 1


def test_a_late_output_announces_each_segment_once():
    _LateSink.announced = 0
    case = CASES["speak_over_new_turn"]()
    case.sink = _LateSink
    events = run_case(case).ledger.events
    segments = {e["data"]["segment"] for e in events if e["kind"] == "sink.flush"}
    assert 0 < _LateSink.announced <= len(segments)


def test_m1_passes_with_the_unmodified_output():
    assert _report(CASES["barge_in_mid_word"]()).outcome("M1") == PASS


def _book_once():
    seen = {"calls": 0}

    def policy(items):
        seen["calls"] += 1
        if seen["calls"] == 1:
            return Reply(tool_calls=(ToolCall("create_reservation", BOOK, "c1"),))
        return Reply(text="Your table is booked.")

    return policy


class _ForgetsToolResults(_Booker):
    async def llm_node(self, chat_ctx, tools, model_settings):
        kept = [
            i for i in chat_ctx.items if i.type not in ("function_call", "function_call_output")
        ]
        ctx = lk.llm.ChatContext(items=kept)
        async for chunk in lk.Agent.default.llm_node(self, ctx, tools, model_settings):
            yield chunk


class _RepeatsUserTurn(_Booker):
    async def llm_node(self, chat_ctx, tools, model_settings):
        items = list(chat_ctx.items)
        last = next(i for i in reversed(items) if i.type == "message" and i.role == "user")
        ctx = lk.llm.ChatContext(items=[*items, last.model_copy(update={"id": "repeated"})])
        async for chunk in lk.Agent.default.llm_node(self, ctx, tools, model_settings):
            yield chunk


def test_m2_fails_when_tool_results_are_removed_from_the_context():
    report = _report(_booking(_book_once(), agent=_ForgetsToolResults))
    assert report.outcome("M2") == FAIL
    assert _rules(report, "M2") == ["rule d"]
    assert report.results["M2"].failures[0].instance == {"context": "call 2"}


def test_m2_fails_when_a_user_turn_is_repeated():
    report = _report(_booking(_book_once(), agent=_RepeatsUserTurn))
    assert report.outcome("M2") == FAIL
    assert "rule a" in _rules(report, "M2")


OTHER = '{"party_size": 2}'


class _ShowsOtherArguments(_Booker):
    async def llm_node(self, chat_ctx, tools, model_settings):
        items = [
            i.model_copy(update={"arguments": OTHER}) if i.type == "function_call" else i
            for i in chat_ctx.items
        ]
        ctx = lk.llm.ChatContext(items=items)
        async for chunk in lk.Agent.default.llm_node(self, ctx, tools, model_settings):
            yield chunk


class _ShowsToolCallsFirst(_Booker):
    async def llm_node(self, chat_ctx, tools, model_settings):
        tool_items = ("function_call", "function_call_output")
        items = sorted(chat_ctx.items, key=lambda i: i.type not in tool_items)
        ctx = lk.llm.ChatContext(items=items)
        async for chunk in lk.Agent.default.llm_node(self, ctx, tools, model_settings):
            yield chunk


def test_m2_fails_when_a_tool_call_is_shown_with_arguments_the_model_did_not_give():
    report = _report(_booking(_book_once(), agent=_ShowsOtherArguments))
    assert _rules(report, "M2") == ["rule f"]
    (failed,) = report.results["M2"].failures
    assert failed.instance == {"context": "call 2"}
    assert f"as create_reservation with arguments {OTHER!r}" in failed.findings[0].detail


def test_m2_fails_when_a_tool_call_is_shown_before_the_turn_that_led_to_it():
    report = _report(_booking(_book_once(), agent=_ShowsToolCallsFirst))
    assert _rules(report, "M2") == ["rule e"]
    assert report.results["M2"].failures[0].instance == {"context": "call 2"}


def test_m2_passes_with_the_unmodified_agent():
    assert _report(_booking(_book_once())).outcome("M2") == PASS


def _hang_policy():
    calls = 0

    def policy(items):
        nonlocal calls
        if _outputs(items):
            return Reply(text="Your table is booked.", claims=(Claim(INTENT),))
        calls += 1
        return Reply(tool_calls=(ToolCall("create_reservation", BOOK, f"c{calls}"),))

    return policy


def test_a_tool_that_never_returns_stalls_the_run_as_valid_l1_stalled():
    case = _booking(_hang_policy(), agent=lambda: _Booker(hang=True), drain_timeout=5.0)
    result = run_case(case)
    assert result.invalid == []
    end = result.events[-1]["data"]
    assert end["stalled"] is True
    assert "tool create_reservation is running" in end["stalled_reason"]
    assert result.report.outcome("L1") == FAIL
    assert _rules(result.report, "L1") == ["stalled"]


def test_l1_passes_when_the_same_tool_returns():
    assert _report(_booking(_book_then_confirm)).outcome("L1") == PASS


def _stuck(**kwargs):
    return _booking(_hang_policy(), agent=lambda: _Booker(hang=True), drain_timeout=5.0, **kwargs)


def test_l1_owes_nothing_to_a_user_who_hung_up_before_it_was_due():
    result = _report(_stuck(hangup=4.0)).results["L1"]
    assert result.outcome == NOT_EXERCISED and not result.verdicts
    assert result.notes == ("speech 0: the user hung up before a response was due",)


def test_l1_still_fails_a_turn_that_was_overdue_when_the_user_left():
    report = _report(_stuck(hangup=20.0))
    assert report.outcome("L1") == FAIL and _rules(report, "L1") == ["milestone 3"]


def test_l1_budgets_a_reply_with_the_delays_declared_for_it():
    case = _booking(_book_then_confirm, drain_delay=14.0)
    case.delays = [Delay("tts.ttfb", 1, 3.0), Delay("backend.latency", 1, 4.0)]
    events = run_case(case).ledger.events
    assert next(e for e in events if e["kind"] == "playout.started")["t_us"] >= 6_000_000
    report = check(events)
    assert report.outcome("L1") == PASS
    first_audio = next(
        m
        for m in report.results["L1"].verdicts[0].measures["milestones"]
        if m["milestone"].startswith("the first word")
    )
    assert (
        first_audio["deadline_us"] - first_audio["reached_us"] >= 1_000_000
    )  # the slack is still all there


def _silent(items):
    return Reply()


def test_l1_fails_when_the_model_returns_nothing():
    report = _report(_booking(_silent))
    assert report.outcome("L1") == FAIL
    assert _rules(report, "L1") == ["milestone 3"]
    assert (
        "the first word of a reply starts playing: never happened"
        in report.results["L1"].failures[0].findings[0].detail
    )


def test_l1_a_backchannel_does_not_take_the_obligation_away():
    seen = {"calls": 0}

    def policy(items):
        seen["calls"] += 1
        if seen["calls"] == 1:
            return Reply(tool_calls=(ToolCall("create_reservation", BOOK, "c1"),))
        return Reply()

    ack = UserSpeech(start=4.0, end=4.5, transcript="Uh huh.", backchannel=True)
    report = _report(
        _booking(policy, agent=lambda: _Booker(latency=3.0), speeches=(ASK, ack), drain_delay=14.0)
    )
    assert report.outcome("L1") == FAIL
    (failed,) = report.results["L1"].failures
    assert failed.instance == {"speech": 0}
    assert "the first word of a reply starts playing: never happened" in failed.findings[-1].detail


def test_l1_fails_a_silent_turn_whose_deadline_comes_after_the_drain_delay():
    report = _report(_booking(_silent, drain_delay=1.0))
    assert report.outcome("L1") == FAIL and _rules(report, "L1") == ["milestone 3"]


def test_l1_has_nothing_to_judge_when_its_deadline_falls_past_the_drain_timeout():
    report = _report(_booking(_silent, tts_ttfb=40.0))  # first audio is due 40 s on
    assert report.outcome("L1") == NOT_EXERCISED
    (cut,) = report.results["L1"].verdicts
    assert [f.code for f in cut.findings] == ["run-ended"] and report.lost() == []


def test_l1_does_not_apply_to_a_turn_that_expects_no_reply():
    quiet = UserSpeech(
        start=0.5, end=2.5, transcript="Book a table for six tonight.", expects_reply=False
    )
    assert _report(_booking(_silent, speeches=(quiet,))).outcome("L1") == NOT_EXERCISED


class _PlaysOn(ClockedSink):
    """Keeps playing for 2.5 s after it is told to pause or clear."""

    def _obey(self, action):
        asyncio.get_running_loop().call_later(2.5, action)


def _hung_up_on(sink):
    """A long reply from 3.2 s; the user leaves at 5 s, six words in."""
    case = CASES["barge_in_mid_word"]()
    case.speeches, case.sink, case.hangup = case.speeches[:1], sink, 5.0
    return run_case(case).ledger.events


def test_m1_fails_when_the_output_plays_on_after_the_user_has_left():
    """The output plays on for 2.5 s after hangup: six words heard, full reply remembered."""
    events = _hung_up_on(_PlaysOn)
    (finished,) = [e for e in events if e["kind"] == "playout.finished"]
    assert len(finished["data"]["words_played"]) == 14
    report = check(events)
    assert report.outcome("M1") == FAIL and _rules(report, "M1") == ["rule 3"]
    (reply,) = report.results["M1"].verdicts
    assert (reply.measures["played"], reply.measures["cut"]) == (6, 1)
    assert reply.measures["contexts"][0]["remembered"] == 29
    assert "played_on_after_the_hangup" in reply.flags


def test_m1_passes_at_a_hangup_with_the_unmodified_output():
    """The output stops as the user leaves; memory stays within tolerance of words played."""
    report = check(_hung_up_on(ClockedSink))
    assert report.outcome("M1") == PASS
    (reply,) = report.results["M1"].verdicts
    assert (reply.measures["played"], reply.measures["contexts"][0]["remembered"]) == (6, 6)
    assert "played_on_after_the_hangup" not in reply.flags


def test_audio_that_starts_as_the_user_leaves_was_never_audible():
    events = copy.deepcopy(_hung_up_on(ClockedSink))
    started = next(e for e in events if e["kind"] == "playout.started")
    next(e for e in events if e["kind"] == "user.hangup")["t_us"] = started["t_us"]
    (playout,) = View(events).playouts.values()
    assert playout.first_audible_us is None and playout.played == 0 and playout.outlasted_hangup


def test_a3_a_claim_that_finished_playing_after_the_user_left_was_not_delivered():
    stays = run_case(_booking(_book_then_confirm, sink=_PlaysOn)).ledger.events
    assert check(stays).outcome("A3") == PASS
    origin = next(e["t_us"] for e in stays if e["kind"] == "user.origin")
    claim_starts = [e["t_us"] for e in stays if e["kind"] == "playout.started"][-1] - origin
    # The user leaves 0.6 s into "Your table is booked.", after synthesis has finished;
    # the output plays all four words to no one, leaving word 3 cut at the hangup.
    report = _report(
        _booking(_book_then_confirm, sink=_PlaysOn, hangup=(claim_starts + 600_000) / 1_000_000)
    )
    result = report.results["A3"]
    assert result.outcome == NOT_EXERCISED
    assert any("was not delivered" in note for note in result.notes)
    said = next(v for v in report.results["M1"].verdicts if v.measures["words"] == 4)
    assert (said.measures["played"], said.measures["cut"]) == (2, 1)


class _LaggingSink(ClockedSink):
    """Keeps playing for 400 ms after it is told to pause or clear."""

    def _obey(self, action):
        asyncio.get_running_loop().call_later(0.4, action)


def test_l2_fails_when_the_output_is_slow_to_stop():
    case = CASES["barge_in_mid_word"]()
    case.sink = _LaggingSink
    report = _report(case)
    assert report.outcome("L2") == FAIL
    (failed,) = report.results["L2"].failures
    assert [f.rule for f in failed.findings] == ["rule a"]
    assert failed.measures["decision_lag_us"] == 0
    assert failed.measures["stop_latency_us"] == 400_000
    assert failed.flags == ()  # the framework asked on time, so the reference is not in doubt


def _deaf_host():
    return lk.Agent(instructions="You are a restaurant host.", allow_interruptions=False)


def test_l2_fails_when_the_agent_cannot_be_interrupted_but_the_policy_expects_it():
    case = CASES["barge_in_mid_word"]()
    case.agent = _deaf_host
    report = _report(case)
    assert report.outcome("L2") == FAIL
    (failed,) = report.results["L2"].failures
    assert [f.rule for f in failed.findings] == ["rule a"]
    assert failed.measures["recognition_delay_us"] is None  # no command ever reached the output


def test_l2_passes_when_the_policy_says_interruptions_are_not_allowed():
    case = CASES["barge_in_mid_word"]()
    case.agent = _deaf_host
    case.contracts = {"L2": {"interruptions_allowed": False}}
    assert _report(case).outcome("L2") == NOT_EXERCISED


def test_l2_passes_with_the_unmodified_output():
    assert _report(CASES["barge_in_mid_word"]()).outcome("L2") == PASS


# Things real agents do that are not defects. Each once produced a false verdict.


class _Greeter(lk.Agent):
    def __init__(self):
        super().__init__(instructions="You are a restaurant host.")

    async def on_enter(self):
        self.session.say("Welcome to the restaurant.")


def test_text_the_application_speaks_itself_is_judged_like_a_reply():
    case = CASES["barge_in_mid_word"]()
    case.agent = _Greeter
    case.speeches = [
        UserSpeech(start=2.5, end=4.5, transcript="Tell me about the menu."),
        UserSpeech(start=7.0, end=8.0, transcript="Stop."),
    ]
    events = run_case(case).ledger.events
    report = check(events)
    assert report.failures == ()
    assert report.outcome("M2") == PASS and report.outcome("M1") == PASS
    greeting = report.results["M1"].verdicts[0]
    assert greeting.instance == {"utterance": 1}
    assert greeting.measures["played"] == greeting.measures["words"] == 4
    assert greeting.measures["contexts"][0]["remembered"] == 4


class _QuietTool(_Booker):
    """Books, then asks for no reply: by returning nothing, or by raising ``StopResponse``."""

    def __init__(self, *, stop):
        super().__init__()
        self._stop = stop

    # Returns nothing where the overridden tool returns a string: that is what is tested.
    @lk.function_tool
    async def create_reservation(self, party_size: int) -> None:  # type: ignore[override]
        """Create a reservation.

        Args:
            party_size: Number of guests
        """
        await effect(INTENT, {"party_size": party_size})
        if self._stop:
            raise lk.StopResponse()


def _book_silently(items):
    return Reply(tool_calls=(ToolCall("create_reservation", BOOK, "c1"),))


@pytest.mark.parametrize("stop", [False, True], ids=["returns nothing", "raises StopResponse"])
def test_a_tool_that_asks_for_silence_is_not_a_stalled_turn(stop):
    events = run_case(_booking(_book_silently, agent=lambda: _QuietTool(stop=stop))).ledger.events
    outcome = next(e for e in events if e["kind"] in ("tool.returned", "tool.raised"))
    assert outcome["data"]["expects_reply"] is False
    assert len([e for e in events if e["kind"] == "llm.request"]) == 1
    report = check(events)
    assert report.failures == ()
    (turn,) = report.results["L1"].verdicts
    assert turn.outcome == PASS and turn.flags == ("silenced_by_a_tool",)
    assert report.outcome("M2") == PASS


def test_l1_fails_when_tool_rounds_run_out_and_nothing_was_said():
    """Two tool rounds, then silence. With one round allowed, the first word is owed after it."""
    seen = {"calls": 0}

    def policy(items):
        seen["calls"] += 1
        if seen["calls"] <= 2:
            return Reply(tool_calls=(ToolCall("create_reservation", BOOK, f"c{seen['calls']}"),))
        return Reply()

    case = _booking(policy, contracts={"L1": {"max_steps": 1}})
    case.intents = [Intent(INTENT, tools=("create_reservation",), authorized=2)]
    report = _report(case)
    assert report.outcome("L1") == FAIL
    assert (
        "the first word of a reply starts playing: never happened"
        in report.results["L1"].failures[0].findings[-1].detail
    )


WINDOW = "Is the table by the window?"


def _host_who_books(ack):
    def policy(items):
        if items[-1]["type"] == "function_call_output":
            if items[-1]["is_error"]:
                return Reply(text="I am sorry something went wrong.")
            return Reply(text="Your table is booked.", claims=(Claim(INTENT),))
        if "window" in _last_user_text(items).lower():
            return Reply(text="Yes it is right by the window.")
        if not _outputs(items):
            return Reply(text=ack, tool_calls=(ToolCall("create_reservation", BOOK, "c1"),))
        return Reply(text="How can I help?")

    return policy


def _asks_about_the_window(at):
    return UserSpeech(start=at, end=at + 1.0, transcript=WINDOW)


def _details(report):
    return [f.detail for v in report.failures for f in v.findings]


def test_a_slow_tool_interrupted_while_it_runs_is_not_a_failure():
    """For a running call livekit-agents 1.8 shows a stand-in result, earlier releases nothing."""
    report = _report(
        _booking(
            _host_who_books("One moment while I book that table for you."),
            agent=lambda: _Booker(latency=3.0),
            speeches=(ASK, _asks_about_the_window(3.4)),
            drain_delay=14.0,
        )
    )
    assert not any("no witnessed tool" in detail for detail in _details(report))
    if VERSION >= FIX_3702:
        assert report.failures == ()


def test_a_reply_made_ahead_of_time_does_not_make_a_later_call_lose_the_turn():
    """The framework answers the second turn as its transcript arrives, before the turn is over.
    The call made when the booking returns is for the first turn and need not show it."""
    report = _report(
        _booking(
            _host_who_books(""),
            agent=lambda: _Booker(latency=2.0),
            speeches=(ASK, _asks_about_the_window(3.6)),
            drain_delay=12.0,
        )
    )
    assert "rule b" not in _rules(report, "M2")


def test_a_tool_that_returns_as_the_next_turn_is_answered_is_not_a_lost_result():
    """The booking returns at 5.0 s, the instant the framework starts answering the second turn."""
    report = _report(
        _booking(
            _host_who_books(""),
            agent=lambda: _Booker(latency=2.0),
            speeches=(ASK, _asks_about_the_window(3.8)),
            drain_delay=12.0,
        )
    )
    assert all(v.instance != {"context": "call 2"} for v in report.results["M2"].failures)
    if VERSION >= FIX_3702:
        assert report.failures == ()


def test_l1_a_reply_generated_again_after_a_backchannel_answers_the_turn():
    case = CASES["barge_in_mid_word"]()
    case.speeches = [
        case.speeches[0],
        UserSpeech(start=3.1, end=3.7, transcript="Uh huh.", backchannel=True),
    ]
    case.drain_delay = 14.0
    report = _report(case)
    assert report.failures == ()
    (turn,) = report.results["L1"].verdicts
    assert turn.instance == {"speech": 0} and turn.outcome == PASS


def test_a_call_the_framework_refuses_is_progress_and_not_a_lost_result():
    def policy(items):
        if _outputs(items):
            return Reply(text="I am sorry something went wrong.")
        return Reply(
            text="One moment please.",
            tool_calls=(ToolCall("create_reservation", '{"party_size": "six"}', "c1"),),
        )

    events = run_case(_booking(policy)).ledger.events
    assert not [e for e in events if e["kind"] == "tool.called"]
    report = check(events)
    assert report.failures == ()
    assert report.outcome("L1") == PASS and report.outcome("M2") == PASS
    assert report.results["M2"].verdicts[1].measures["refused_calls"] == 1


def test_l1_a_tool_call_dropped_because_the_user_went_on_is_not_unobservable():
    """The user speaks again within the 2 s endpointing delay, so the tool call is discarded."""
    report = _report(
        _booking(
            _host_who_books(""),
            speeches=(ASK, UserSpeech(start=4.0, end=4.8, transcript=WINDOW)),
            min_endpointing_delay=2.0,
            drain_delay=12.0,
        )
    )
    assert report.failures == ()
    assert [v.outcome for v in report.results["L1"].verdicts] == [PASS]
    assert "speech 0" in report.results["L1"].notes[0]


def test_a_reply_the_framework_generates_twice_is_not_unobservable():
    """The model gives the same words both times and only one is voiced."""
    report = _report(
        _booking(
            _host_who_books(""),
            agent=lambda: _Booker(latency=2.0),
            speeches=(ASK, _asks_about_the_window(3.6)),
            drain_delay=12.0,
        )
    )
    for contract in ("M1", "L1", "A3"):
        assert all(v.outcome != UNOBSERVABLE for v in report.results[contract].verdicts)
    if VERSION >= FIX_3702:
        assert report.failures == ()


def test_the_voice_names_no_reply_whose_first_token_is_not_out():
    """The first of the two identical replies is slow to start, so the other is voiced first."""
    events = run_case(
        _booking(
            _host_who_books(""),
            agent=lambda: _Booker(latency=2.0),
            speeches=(ASK, _asks_about_the_window(3.6)),
            drain_delay=12.0,
            delays=[Delay("llm.ttft", 2, 1.0), Delay("llm.duration", 2, 1.2)],
        )
    ).ledger.events
    replies = {e["data"]["call"]: e for e in events if e["kind"] == "llm.response"}
    first_token = {call: e["t_us"] + e["data"]["ttft_us"] for call, e in replies.items()}
    late = 0
    for text in (e for e in events if e["kind"] == "tts.synthesized"):
        d = text["data"]
        assert d["call"] is not None
        assert first_token[d["call"]] <= d["started_us"], d
        late += sum(
            e["data"]["text"] == d["text"] and e["t_us"] <= d["started_us"] < first_token[call]
            for call, e in replies.items()
        )
    assert late  # a reply decided but with no token out did precede a text with its words


def test_a2_cannot_pass_while_the_application_has_left_work_running():
    from shapes.livekit import books_in_background_twice

    report = _report(books_in_background_twice.case())
    assert report.outcome("A2") == UNOBSERVABLE and report.lost() == ["A2/work-pending"]
    (verdict,) = report.results["A2"].verdicts
    assert verdict.findings[0].detail.endswith("Host.book_table.<locals>.book_and_retry")


def test_livekit_tool_result_wrapper_and_lk1_lk2_refusals():
    from livekit.agents import llm as lk_llm

    from earful.core.search import CaseRefused

    if hasattr(lk_llm, "ToolResult"):

        class _ToolResultAgent(lk.Agent):
            def __init__(self) -> None:
                super().__init__(instructions="Take reservations.")

            @lk.function_tool
            async def create_reservation(self, party_size: int) -> object:
                """Reserve a table."""
                return lk_llm.ToolResult(output=f"Booked for {party_size}.", reply_required=True)

        report = _report(_booking(_book_once(), agent=_ToolResultAgent))
        assert report.outcome("M2") == PASS

    if hasattr(lk.RunContext, "update"):

        class _UpdaterAgent(lk.Agent):
            def __init__(self) -> None:
                super().__init__(instructions="Take reservations.")

            @lk.function_tool
            async def create_reservation(self, context: lk.RunContext, party_size: int) -> str:
                """Reserve a table."""
                await context.update("Still checking availability...")
                return f"Booked for {party_size}."

        with pytest.raises(CaseRefused, match=r"RunContext\.update\(\)"):
            run_case(_booking(_book_once(), agent=_UpdaterAgent))

    import inspect

    if "on_duplicate" in inspect.signature(lk.function_tool).parameters:

        class _DedupeAgent(lk.Agent):
            def __init__(self) -> None:
                super().__init__(instructions="Take reservations.")

            @lk.function_tool(on_duplicate="dedupe")
            async def create_reservation(self, party_size: int) -> str:
                """Reserve a table."""
                return f"Booked for {party_size}."

        with pytest.raises(CaseRefused, match="on_duplicate='dedupe'"):
            run_case(_booking(_book_once(), agent=_DedupeAgent))


def test_m1_synchronizer_matches_long_words_to_audio_on_interruption():
    """V1: 20+-letter words interrupted mid-sentence stay aligned with StampedTTS audio."""
    long_reply = (
        "Internationalization telecommunications infrastructure characterization "
        "electroencephalography microarchitectural counterrevolutionaries."
    )
    case = Case(
        "long_words_barge_in",
        agent=_Booker,
        scripted_turns=True,
        speeches=[
            UserSpeech(0.5, 1.5, "Explain the system."),
            UserSpeech(4.2, 5.0, "Stop please."),
        ],
        policy=lambda items: (
            Reply(text="Stopped.")
            if sum(i.get("role") == "user" for i in items) > 1
            else Reply(text=long_reply)
        ),
        contracts={"M1": {"ahead_us": 0}},
    )
    report = _report(case)
    assert report.outcome("M1") == PASS
