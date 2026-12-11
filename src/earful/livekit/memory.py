"""Which reply each model call, voice stream and remembered message serves, read by id."""

from __future__ import annotations

from contextvars import ContextVar
from functools import wraps
from typing import Any

from ..core.context_policy import context_op_of
from ..scripted.kernel.raised import Raised
from ..scripted.model import Replies
from . import seams

EXTRA = "earful_call"  # the key of the model call in the extra data of a chunk and a chat item

# Set in the task the framework runs an agent's llm_node in: the context and agent class name.
_REPLY_NODE: ContextVar[Any] = ContextVar("earful_reply_node", default=None)
_REPLY_AGENT: ContextVar[str | None] = ContextVar("earful_reply_agent", default=None)
# Set in the task the framework runs an agent's tts_node in: the active agent label.
_VOICE_AGENT: ContextVar[str | None] = ContextVar("earful_voice_agent", default=None)


class Handles:
    """The framework's speech handles, numbered from 1 in the order they were created."""

    def __init__(self) -> None:
        self._numbers: dict[int, int] = {}
        self.seen: list[Any] = []
        self.items: dict[str, tuple[int, int]] = {}
        self.sources: dict[int, str] = {}
        self.created_seq: dict[int, int] = {}
        self._agent_labels: dict[int, str] = {}
        self._agent_counts: dict[str, int] = {}
        self._agents: list[Any] = []

    def agent_label(self, agent: Any) -> str:
        """Stable label for an agent instance, disambiguating multiple instances of one class."""
        key = id(agent)
        if key not in self._agent_labels:
            self._agents.append(agent)  # kept so its id is never reused for another agent
            cls_name = type(agent).__name__
            count = self._agent_counts.get(cls_name, 0) + 1
            self._agent_counts[cls_name] = count
            self._agent_labels[key] = cls_name if count == 1 else f"{cls_name}#{count}"
        return self._agent_labels[key]

    def number(self, handle: Any) -> int:
        if id(handle) not in self._numbers:
            self.seen.append(handle)  # kept, so that its id is never another handle's
            number = self._numbers[id(handle)] = len(self.seen)

            def added(item: Any) -> None:
                self.items[item.id] = (number, seams.steps(handle))

            seams.watch_speech_items(handle, added)
        return self._numbers[id(handle)]


def enter_reply_node(chat_ctx: Any, agent: str) -> None:
    """Note, in the task the framework runs an llm_node in, the context and agent name."""
    _REPLY_NODE.set(chat_ctx)
    _REPLY_AGENT.set(agent)


def node_agent() -> str | None:
    """The agent whose llm_node is generating the reply in this task."""
    return _REPLY_AGENT.get()


def enter_voice_node(agent: str) -> None:
    """Note, in the task the framework runs a tts_node in, the active agent label."""
    _VOICE_AGENT.set(agent)


def voice_agent() -> str | None:
    """The agent whose tts_node is voicing speech in this task."""
    return _VOICE_AGENT.get()


def node_context() -> Any:
    """The context the agent's llm_node was given, inside the reply being generated now."""
    return _REPLY_NODE.get()


def serving(handles: Handles, *, voice: bool) -> tuple[int, int] | None:
    """The speech handle and step that a model call or a voice stream begun now serves, or
    None outside the framework's reply and speech nodes."""
    inside = _VOICE_AGENT.get() is not None if voice else _REPLY_NODE.get() is not None
    handle = seams.speech_handle() if inside else None
    return None if handle is None else (handles.number(handle), seams.steps(handle))


def watch_agent(
    agent: Any,
    raised: Raised,
    handles: Handles | None = None,
    *,
    on_update_options: Any = None,
) -> None:
    """Bind reply/voice node context vars and capture exceptions escaping agent override hooks."""
    if seams.is_agent_watched(agent):
        return
    seams.mark_agent_watched(agent)
    agent_name = handles.agent_label(agent) if handles is not None else type(agent).__name__

    orig_llm = seams.agent_hook(agent, "llm_node")
    if callable(orig_llm):
        wrapped_llm = raised.wrap(orig_llm, where=f"{agent_name}.llm_node", stream=True)

        @wraps(orig_llm)
        def llm_node(chat_ctx: Any, tools: Any, model_settings: Any) -> Any:
            enter_reply_node(chat_ctx, agent_name)
            return wrapped_llm(chat_ctx, tools, model_settings)

        seams.set_agent_hook(agent, "llm_node", llm_node)

    orig_tts = seams.agent_hook(agent, "tts_node")
    if callable(orig_tts):
        wrapped_tts = raised.wrap(orig_tts, where=f"{agent_name}.tts_node", stream=True)

        @wraps(orig_tts)
        def tts_node(text: Any, model_settings: Any) -> Any:
            enter_voice_node(agent_name)
            return wrapped_tts(text, model_settings)

        seams.set_agent_hook(agent, "tts_node", tts_node)

    for hook_name, is_stream in (
        ("on_enter", False),
        ("on_exit", False),
        ("on_user_turn_completed", False),
        ("on_user_turn_exceeded", False),
        ("stt_node", True),
        ("transcription_node", True),
    ):
        orig = seams.agent_hook(agent, hook_name)
        if callable(orig):
            seams.set_agent_hook(
                agent,
                hook_name,
                raised.wrap(orig, where=f"{agent_name}.{hook_name}", stream=is_stream),
            )

    if on_update_options is not None:

        def _make_update_options(orig_update: Any) -> Any:
            def _update_options(*args: Any, **kwargs: Any) -> Any:
                return on_update_options(agent, agent_name, orig_update, *args, **kwargs)

            return _update_options

        seams.wrap_agent_update_options(agent, _make_update_options)


def watch_session_events(session: Any, raised: Raised) -> None:
    """Wrap application callbacks registered via session.on / session.once to capture errors.
    One wrapper per event and callback, so that the emitter's rules hold: registering a
    callback twice registers it once, and ``off`` removes it from that event alone."""
    wrapped: dict[tuple[Any, Any], Any] = {}

    def _wrapper(event: Any, callback: Any) -> Any:
        if (event, callback) not in wrapped:
            wrapped[event, callback] = raised.wrap(callback, where=f"session.on({event})")
        return wrapped[event, callback]

    def _wrap_reg(register: Any) -> Any:
        def reg(event: Any, callback: Any = None) -> Any:
            if callback is None:

                def decorator(fn: Any) -> Any:
                    register(event, _wrapper(event, fn))
                    return fn

                return decorator
            return register(event, _wrapper(event, callback))

        return reg

    def _wrap_off(orig_off: Any) -> Any:
        def off(event: Any, callback: Any) -> Any:
            return orig_off(event, wrapped.get((event, callback), callback))

        return off

    seams.wrap_session_events(session, _wrap_reg, _wrap_off)


class Memory:
    """Context items summarized with observed lineage: the reply or utterance an assistant
    message holds, and the delivered speeches a user message holds."""

    def __init__(
        self, replies: Replies, handles: Handles, delivered: list[tuple[int, str]]
    ) -> None:
        self._replies, self._handles, self._delivered = replies, handles, delivered
        self._speeches: dict[str, list[int]] = {}  # message id -> speeches
        self._committed_speeches: set[int] = set()
        self._seeded_ids: set[str] = set()
        self._rt_parts: dict[str, tuple[int, int | None]] = {}  # item_id -> (call, utterance)

    def bind_realtime_message(self, item_id: str, call: int, utterance: int | None) -> None:
        """Record the ``(call, utterance)`` lineage for a realtime assistant message id."""
        self._rt_parts[item_id] = (call, utterance)

    def seed(self, items: list[Any]) -> None:
        """Record starting context item IDs so they are never bound to speeches of the run."""
        for item in items:
            item_id = seams.item_id(item)
            if isinstance(item_id, str):
                self._seeded_ids.add(item_id)

    def on_user_item_added(self, item: Any) -> None:
        """Bind a committed user message to the delivered finals that formed its turn."""
        item_id = seams.item_id(item)
        if not isinstance(item_id, str) or item_id in self._seeded_ids or item_id in self._speeches:
            return
        text = item.text_content or ""
        found = self._match_user(text, set(self._committed_speeches))
        if found:
            self._speeches[item_id] = found
            self._committed_speeches.update(found)

    def items(self, items: list[Any]) -> list[dict[str, Any]]:
        """A context's items, summarized with explicit parts and speeches lineage."""
        out: list[dict[str, Any]] = [seams.summarize_item(item) for item in items]
        users = [
            n
            for n, summary in enumerate(out)
            if summary["type"] == "message" and summary["role"] == "user"
        ]
        claimed: set[int] = set()
        for n in users:
            item_id = seams.item_id(items[n])
            if isinstance(item_id, str) and item_id in self._speeches:
                claimed.update(self._speeches[item_id])
        for n in users:
            out[n]["speeches"] = self._user(items[n], out[n]["text"] or "", claimed)
        for item, summary in zip(items, out):
            if summary["type"] == "message" and summary["role"] == "assistant":
                summary["parts"] = self._parts(item, summary["text"] or "")
            op = context_op_of(item)
            if op is not None:
                summary["context_op"] = op
        return out

    def _parts(self, item: Any, text: str) -> list[dict[str, Any]]:
        def part(call: int | None, utterance: int | None) -> list[dict[str, Any]]:
            return [{"call": call, "utterance": utterance, "from": 0, "to": len(text)}]

        item_id = seams.item_id(item)
        if isinstance(item_id, str) and item_id in self._rt_parts:
            rt_call, rt_utt = self._rt_parts[item_id]
            return part(rt_call, None) if rt_call is not None else part(None, rt_utt)
        call = (seams.item_extra(item) or {}).get(EXTRA)
        if isinstance(call, int):
            return part(call, None)
        served = self._handles.items.get(item_id) if isinstance(item_id, str) else None
        if served is not None and served in self._replies.serving:
            return part(self._replies.serving[served], None)
        for handle in self._handles.seen:
            if not any(seams.item_id(said) == item_id for said in seams.chat_items(handle)):
                continue
            number = self._handles.number(handle)
            utterance = self._replies.application.get(number)
            if utterance is not None:
                return part(None, utterance)
            calls = [c for (h, _step), c in self._replies.serving.items() if h == number]
            return part(calls[0], None) if len(calls) == 1 else []
        return []

    def _match_user(self, text: str, claimed: set[int]) -> list[int]:
        free = [(speech, said) for speech, said in self._delivered if speech not in claimed]
        for end in range(len(free), 0, -1):
            for start in range(end - 1, -1, -1):
                joined = " ".join(said for _speech, said in free[start:end]).lstrip()
                if joined == text:
                    return [speech for speech, _said in free[start:end]]
                if len(joined) > len(text):
                    break
        return []

    def _user(self, item: Any, text: str, claimed: set[int]) -> list[int]:
        """The delivered finals bound to this user message."""
        item_id = seams.item_id(item)
        if isinstance(item_id, str):
            if item_id in self._seeded_ids:
                return []
            known = self._speeches.get(item_id)
            if known is not None:
                return list(known)
        found = self._match_user(text, claimed)
        if found:
            claimed.update(found)
            if isinstance(item_id, str):
                self._speeches[item_id] = found
                self._committed_speeches.update(found)
        return found
