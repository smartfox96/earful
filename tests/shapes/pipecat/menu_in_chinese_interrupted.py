"""A bot replies in Chinese without spaces, and the caller interrupts the reply."""

from pipecat.processors.aggregators.llm_context import LLMContext

from earful.pipecat import Case, ScriptedModel, UserSpeech, user_said
from shapes.corpus import judged

MENU = "今晚我们有烤南瓜汤作为开胃菜然后是柠檬黄油烤鲈鱼或者慢炖牛小排甜点是黑巧克力挞"


def case() -> Case:
    return Case(
        name="menu_in_chinese_interrupted",
        bot=lambda llm: LLMContext(),
        speeches=[UserSpeech(0.5, 2.5, "请介绍一下菜单"), UserSpeech(5, 6, "停")],
        policy=ScriptedModel().when(user_said("停"), say="好的").otherwise(say=MENU),
        seconds_per_letter=0.15,
        tts_word_timestamps=True,
    )


SHOULD = judged(M1="pass", M2="pass", L2="pass")
