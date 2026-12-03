"""A bot switches tools during a call, after its initial tool list was recorded."""

from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.llm_service import FunctionCallParams, LLMService

from earful.pipecat import Case, ScriptedModel, UserSpeech, tool_returned
from shapes.corpus import refused


def bot(llm: LLMService) -> LLMContext:
    async def confirm(params: FunctionCallParams) -> None:
        await params.result_callback("confirmed")

    async def look_up(params: FunctionCallParams) -> None:
        llm.register_function("confirm", confirm)
        await params.result_callback("found")

    llm.register_function("look_up", look_up)
    return LLMContext()


def case() -> Case:
    return Case(
        name="late_function_registration",
        bot=bot,
        speeches=[UserSpeech(0.5, 1.5, "Look it up.")],
        policy=ScriptedModel()
        .when(tool_returned("confirm"), say="Confirmed.")
        .when(tool_returned("look_up"), call="confirm")
        .otherwise(call="look_up"),
    )


SHOULD = refused("the bot registered 'confirm' after bot() returned")
