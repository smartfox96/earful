"""A registered async booking survives the caller's interruption."""

from dataclasses import replace

from earful.pipecat import Case
from earful.pipecat.cases import async_tool_interrupted
from shapes.corpus import judged


def case() -> Case:
    return replace(async_tool_interrupted(), name="async_tool_survives_barge_in")


SHOULD = judged(A2="pass", M2="pass")
