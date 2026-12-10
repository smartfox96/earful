"""A booking agent whose scenario lets an intent it never declares be written again after
the user retires it."""

from __future__ import annotations

import dataclasses

from earful.pipecat import Case
from shapes.corpus import refused
from shapes.pipecat import booking


def case() -> Case:
    contracts = {"A1": {"reissue_allowed": ["no-such-intent"]}}
    return dataclasses.replace(
        booking.case(), name="reissue_for_unknown_intent", contracts=contracts
    )


SHOULD = refused("no-such-intent")
