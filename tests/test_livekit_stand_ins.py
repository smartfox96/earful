"""Each stand-in Earful gives a LiveKit application in place of a LiveKit object has the
real class's public members with the real signatures, or names, per release, those it does
not model. Reading one of those makes the run invalid and names it."""

from __future__ import annotations

import inspect
from typing import Any

import pytest

pytest.importorskip("livekit.agents")

import livekit.agents as lk
from livekit import rtc
from livekit.agents.ipc.inference_executor import InferenceExecutor

from earful.core.witnessing import failures_into
from earful.livekit.container import NotModelled, VirtualJobContext

_JOB_CONTEXT_15 = {
    "add_participant_entrypoint",
    "add_sip_participant",
    "make_session_report",
    "session_directory",
    "token_claims",
}
_JOB_CONTEXT_18 = _JOB_CONTEXT_15 | {"inference_headers"}
_JOB_CONTEXT_191 = _JOB_CONTEXT_18 | {"create_participant_token"}

_ROOM_15 = {
    "connect",
    "creation_time",
    "departure_timeout",
    "e2ee_manager",
    "empty_timeout",
    "get_rtc_stats",
    "is_recording",
    "num_participants",
    "num_publishers",
    "register_byte_stream_handler",
    "register_text_stream_handler",
    "unregister_byte_stream_handler",
    "unregister_text_stream_handler",
}
_ROOM_16 = _ROOM_15 | {"simulate_scenario"}

_PARTICIPANT_15 = {"disconnect_reason", "joined_at", "permissions", "state"}
_PARTICIPANT_16 = _PARTICIPANT_15 | {"connection_quality", "kind_details"}

_SURFACE_15 = {
    "JobContext": _JOB_CONTEXT_15,
    "Room": _ROOM_15,
    "RemoteParticipant": _PARTICIPANT_15,
    "InferenceExecutor": set(),
}
_SURFACE_16 = {
    "JobContext": _JOB_CONTEXT_15,
    "Room": _ROOM_16,
    "RemoteParticipant": _PARTICIPANT_16,
    "InferenceExecutor": set(),
}
_SURFACE_18 = {
    "JobContext": _JOB_CONTEXT_18,
    "Room": _ROOM_16,
    "RemoteParticipant": _PARTICIPANT_16,
    "InferenceExecutor": set(),
}
_SURFACE_191 = {
    "JobContext": _JOB_CONTEXT_191,
    "Room": _ROOM_16,
    "RemoteParticipant": _PARTICIPANT_16,
    "InferenceExecutor": set(),
}

# What each stand-in does not model, by livekit-agents release. A release that adds a member
# fails here until the member is modelled or listed.
UNMODELLED: dict[str, dict[str, set[str]]] = {
    "1.5.6": _SURFACE_15,
    "1.5.7": _SURFACE_15,
    "1.6.5": _SURFACE_16,
    "1.6.6": _SURFACE_16,
    "1.8.12": _SURFACE_18,
    "1.8.13": _SURFACE_18,
    "1.9.0": _SURFACE_18,
    "1.9.1": _SURFACE_191,
    "1.9.2": _SURFACE_191,
}


def _pairs() -> list[tuple[str, object, type]]:
    ctx = VirtualJobContext()
    caller = next(iter(ctx.room.remote_participants.values()))
    return [
        ("JobContext", ctx, lk.JobContext),
        ("Room", ctx.room, rtc.Room),
        ("RemoteParticipant", caller, rtc.RemoteParticipant),
        ("InferenceExecutor", ctx.inference_executor, InferenceExecutor),
    ]


def _public(cls: type) -> set[str]:
    return {name for name in dir(cls) if not name.startswith("_")}


def _modelled(stand_in: object) -> set[str]:
    return _public(type(stand_in)) | {n for n in vars(stand_in) if not n.startswith("_")}


def _parameters(member: Any) -> set[str] | None:
    """The names a callable takes, or None when it takes any keyword."""
    try:
        found = inspect.signature(member).parameters.values()
    except (TypeError, ValueError):
        return None
    if any(p.kind is p.VAR_KEYWORD for p in found):
        return None
    return {p.name for p in found if p.name != "self" and p.kind is not p.VAR_POSITIONAL}


@pytest.fixture
def unmodelled() -> dict[str, set[str]]:
    if lk.__version__ not in UNMODELLED:
        pytest.skip(f"no stand-in surface is recorded for livekit-agents {lk.__version__}")
    return UNMODELLED[lk.__version__]


@pytest.mark.parametrize("index", range(4))
def test_a_stand_in_has_its_class_members_or_names_those_it_does_not_model(index, unmodelled):
    name, stand_in, real = _pairs()[index]
    assert _public(real) - _modelled(stand_in) == unmodelled[name]


@pytest.mark.parametrize("index", range(4))
def test_a_modelled_method_takes_every_argument_the_real_one_takes(index, unmodelled):
    _name, stand_in, real = _pairs()[index]
    narrower = []
    for member in sorted(_public(real) & _public(type(stand_in))):
        ours, theirs = getattr(type(stand_in), member), inspect.getattr_static(real, member)
        if not callable(ours) or not inspect.isfunction(theirs):
            continue
        given, taken = _parameters(theirs), _parameters(ours)
        if given is None or taken is None:
            continue
        if missing := given - taken:
            narrower.append(f"{member}: {sorted(missing)}")
    assert narrower == []


def test_reading_a_member_not_modelled_makes_the_run_invalid_by_name():
    errors: list[str] = []
    ctx = VirtualJobContext()
    with failures_into(errors), pytest.raises(NotModelled, match="JobContext.session_directory"):
        ctx.session_directory  # noqa: B018 - the read is the test
    assert errors == ["JobContext.session_directory is not modelled"]
    assert getattr(ctx.room, "num_participants", None) is None  # what hasattr sees
