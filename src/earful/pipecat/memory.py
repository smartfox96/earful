"""What Pipecat's memory holds of each reply and speech, observed via public aggregator hooks."""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Set as AbstractSet
from typing import Any, cast

from pipecat.frames.frames import (
    Frame,
    LLMContextAssistantTimestampFrame,
    LLMContextFrame,
    LLMContextUserTurnFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMMessagesTransformFrame,
    LLMMessagesUpdateFrame,
    TextFrame,
    TranscriptionFrame,
)

_CONTEXT_EDIT_FRAMES = (
    LLMMessagesAppendFrame,
    LLMMessagesTransformFrame,
    LLMMessagesUpdateFrame,
)
from pipecat.processors.aggregators import async_tool_messages
from pipecat.processors.aggregators.llm_context import LLMStandardMessage

from ..core.context_policy import context_op_of
from ..core.ledger import Ledger
from . import seams

CALL = "earful_call"  # in the metadata of a response's start frame: its model call
SPEECH = "earful_speech"  # in the metadata of a transcription frame: its speech
IN_PROGRESS = "IN_PROGRESS"

SpokenFor = Callable[[str | None], tuple[int | None, int | None]]


class Memory:
    """Assigns stable IDs to messages in one LLMContext and tracks observed reply/speech lineage."""

    def __init__(
        self,
        context: Any,
        errors: list[str],
        spoken_for: SpokenFor,
        ledger: Ledger | None = None,
    ) -> None:
        self._context, self._errors, self._ledger = context, errors, ledger
        self._spoken_for = spoken_for  # voice context_id -> (call, utterance)
        self._ids: dict[int, tuple[str, Any]] = {}  # id(message) -> (item id, message ref)
        self._known: set[int] = set()  # id(message) already accounted for
        self._last_len = 0
        self._parts: list[dict[str, Any]] = []  # spans accumulated since last assistant commit
        self._stopped: list[int] = []  # id(message) awaiting on_assistant_turn_stopped
        self._reply: int | None = None  # model call whose response is streaming
        self._speeches: list[int] = []  # speeches accumulated since last user commit
        self._pending_speech: int | None = None  # speech currently inside user aggregator
        self._lengths: dict[int, int] = {}  # id(aggregator) -> aggregation_string length
        self.parts: dict[int, list[dict[str, Any]]] = {}  # id(message) -> parts
        self._part_texts: dict[int, str] = {}  # id(message) -> content when parts were bound
        self.interrupted: set[int] = set()  # id(message) marked interrupted
        self.speeches: dict[int, list[int]] = {}  # id(message) -> speeches

    def is_primary_context(self, context: Any) -> bool:
        """Whether ``context`` is the pipeline's main conversation context."""
        return context is self._context

    def id_of(self, message: Any) -> str:
        key = id(message)
        if key not in self._ids:
            self._ids[key] = (f"msg_{len(self._ids) + 1}", message)  # kept so id() is never reused
        return self._ids[key][0]

    def seed(self) -> None:
        """Record initial messages so they are not treated as newly committed turns."""
        now = self._context.get_messages()
        for message in now:
            self.id_of(message)
            self._known.add(id(message))
        self._last_len = len(now)

    def watch(self, user: Any, assistant: Any) -> None:
        self._hook(assistant, "on_before_process_frame", self._before_assistant)
        self._hook(assistant, "on_after_process_frame", self._after_assistant)
        self._hook(assistant, "on_before_push_frame", self._assistant_pushes)
        self._hook(user, "on_before_process_frame", self._before_user)
        self._hook(user, "on_after_process_frame", self._after_user)
        self._hook(user, "on_before_push_frame", self._user_pushes)
        assistant.add_event_handler("on_assistant_turn_stopped", self._turn_stopped)

    def _turn_stopped(self, _aggregator: Any, message: Any) -> None:
        if message.content and self._stopped:
            text = message.content if isinstance(message.content, str) else ""
            match_idx = next(
                (i for i, cid in enumerate(self._stopped) if self._part_texts.get(cid) == text),
                0,
            )
            committed = self._stopped.pop(match_idx)
            if message.interrupted:
                self.interrupted.add(committed)
            if self._ledger is not None and committed in self._ids:
                item_id, msg = self._ids[committed]
                item: dict[str, Any] = {
                    "type": "message",
                    "id": item_id,
                    "role": "assistant",
                    "text": text,
                    "interrupted": bool(message.interrupted),
                    "parts": self.parts_for(msg, text),
                }
                op = context_op_of(msg)
                if op is not None:
                    item["context_op"] = op
                self._ledger.append("llm", "memory.committed", item=item)

    def _hook(self, processor: Any, event: str, handler: Callable[[Any, Frame], None]) -> None:
        errors = self._errors

        def recorded(aggregator: Any, frame: Frame) -> None:
            try:
                handler(aggregator, frame)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"the memory witness raised {type(exc).__name__}: {exc}")

        processor.add_event_handler(event, recorded)

    def _new_messages(self) -> list[Any]:
        """Messages newly added to the context since the previous check (O(1) when unchanged)."""
        now = self._context.get_messages()
        count = len(now)
        if count == self._last_len and (count == 0 or id(now[-1]) in self._known):
            return []
        if count > self._last_len and (
            self._last_len == 0 or id(now[self._last_len - 1]) in self._known
        ):
            added = [m for m in now[self._last_len :] if id(m) not in self._known]
        else:
            added = [m for m in now if id(m) not in self._known]
        for message in added:
            self.id_of(message)
            self._known.add(id(message))
        self._last_len = count
        return added

    def _before_assistant(self, aggregator: Any, frame: Frame) -> None:
        if isinstance(frame, TextFrame) and not isinstance(frame, TranscriptionFrame):
            self._lengths[id(aggregator)] = len(aggregator.aggregation_string())

    def _before_user(self, aggregator: Any, frame: Frame) -> None:
        if isinstance(frame, TranscriptionFrame):
            self._lengths[id(aggregator)] = len(aggregator.aggregation_string())
            speech = frame.metadata.get(SPEECH)
            self._pending_speech = (
                speech if isinstance(speech, int) and frame.text.strip() else None
            )

    def _taken(self, aggregator: Any) -> tuple[int, int, str] | None:
        """The span of text the aggregator's last frame added to its aggregation, if any."""
        text = aggregator.aggregation_string()
        before = self._lengths.get(id(aggregator), 0)
        if len(text) <= before:
            return None
        added = text[before:]
        start = before + len(added) - len(added.lstrip())
        return start, len(text), text

    def _bind_assistant_commits(self) -> None:
        for message in self._new_messages():
            if (
                isinstance(message, dict)
                and message.get("role") == "assistant"
                and isinstance(message.get("content"), str)
                and message["content"]
            ):
                content = message["content"]
                self.parts[id(message)] = _fit_parts(self._parts, content)
                self._part_texts[id(message)] = content
                self._stopped.append(id(message))
                self._parts = []

    def _after_assistant(self, aggregator: Any, frame: Frame) -> None:
        if isinstance(frame, LLMFullResponseStartFrame):
            call = frame.metadata.get(CALL)
            self._reply = call if isinstance(call, int) else None
        elif isinstance(frame, TextFrame) and not isinstance(frame, TranscriptionFrame):
            before = self._lengths.get(id(aggregator), 0)
            if before == 0 and self._parts:
                self._parts = []
            taken = self._taken(aggregator)
            if taken is not None:
                start, end, text = taken
                call, utterance = self._spoken_for(seams.context_id(frame))
                if call is None and utterance is None:
                    call = self._reply  # text the voice was not asked to speak
                if call is not None or utterance is not None:
                    if (
                        self._parts
                        and self._parts[-1]["call"] == call
                        and self._parts[-1]["utterance"] == utterance
                        and self._parts[-1]["to"] <= start
                        and not text[self._parts[-1]["to"] : start].strip()
                    ):
                        self._parts[-1]["to"] = end
                    else:
                        self._parts.append(
                            {"call": call, "utterance": utterance, "from": start, "to": end}
                        )
        if isinstance(frame, _CONTEXT_EDIT_FRAMES):
            self._new_messages()
        else:
            self._bind_assistant_commits()
        if isinstance(frame, LLMFullResponseEndFrame):
            self._reply = None

    def _assistant_pushes(self, _aggregator: Any, frame: Frame) -> None:
        if isinstance(frame, (LLMContextFrame, LLMContextAssistantTimestampFrame)):
            self._bind_assistant_commits()

    def _after_user(self, aggregator: Any, frame: Frame) -> None:
        if isinstance(frame, TranscriptionFrame):
            before = self._lengths.get(id(aggregator), 0)
            if before == 0 and self._speeches:
                self._speeches = []
            if self._taken(aggregator) is not None:
                speech = frame.metadata.get(SPEECH)
                if isinstance(speech, int) and speech not in self._speeches:
                    self._speeches.append(speech)
            self._pending_speech = None

    def _user_pushes(self, _aggregator: Any, frame: Frame) -> None:
        if not isinstance(frame, LLMContextUserTurnFrame):
            return
        if self._pending_speech is not None and self._pending_speech not in self._speeches:
            self._speeches.append(self._pending_speech)
            self._pending_speech = None
        for message in self._new_messages():
            if isinstance(message, dict) and message.get("role") == "user":
                self.speeches[id(message)] = list(self._speeches)
                self._speeches = []

    def parts_for(self, message: Any, text: str) -> list[dict[str, Any]]:
        """Parts for ``message``, adjusted cleanly if its text was later edited in place."""
        key = id(message)
        stored = self.parts.get(key)
        if not stored:
            return []
        if self._part_texts.get(key) == text:
            return stored
        if len(stored) == 1:
            part = stored[0]
            return [
                {"call": part["call"], "utterance": part["utterance"], "from": 0, "to": len(text)}
            ]
        return _fit_parts(stored, text)


def _fit_parts(parts: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    limit = len(text)
    out: list[dict[str, Any]] = []
    at = 0
    for part in parts:
        start = max(at, min(part["from"], limit))
        end = max(start, min(part["to"], limit))
        out.append({"call": part["call"], "utterance": part["utterance"], "from": start, "to": end})
        at = end
    return out


def summarize(
    messages: list[Any],
    error_results: dict[str, str],
    memory: Memory | None,
    cancelled_calls: AbstractSet[str] = frozenset(),
    failed_calls: AbstractSet[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Summarize the messages visible to the model, including deferred tool results, with
    observed reply and speech lineage."""
    items: list[dict[str, Any]] = []
    names: dict[str, str] = {}
    for message in messages:
        if not isinstance(message, dict):
            continue
        key = memory.id_of(message) if memory is not None else None
        role, content = message.get("role"), message.get("content")
        text = content if isinstance(content, str) else None
        if isinstance(content, list):
            text = " ".join(part.get("text", "") for part in content if isinstance(part, dict))
        deferred = async_tool_messages.parse_message(cast(LLMStandardMessage, message))
        if deferred is not None and deferred.kind in ("started", "intermediate"):
            continue
        if role == "tool" or (deferred is not None and deferred.kind == "final"):
            call_id = deferred.tool_call_id if deferred else message.get("tool_call_id")
            if deferred:
                text = deferred.result
            if text == IN_PROGRESS:
                continue  # no result yet; the summaries have no word for that
            is_error = (
                (call_id in error_results and error_results[call_id] == text)
                or (call_id is not None and call_id in cancelled_calls)
                or (call_id is not None and call_id in failed_calls)
                or seams.is_cancelled_async_payload(deferred)
            )
            out_item: dict[str, Any] = {
                "type": "function_call_output",
                "id": key,
                "name": names.get(call_id or ""),
                "output": text,
                "call_id": call_id,
                "is_error": is_error,
            }
            op = context_op_of(message)
            if op is not None:
                out_item["context_op"] = op
            items.append(out_item)
            continue
        if text:
            item: dict[str, Any] = {
                "type": "message",
                "id": key,
                "role": "system" if role == "developer" else role,
                "text": text,
                "interrupted": memory is not None and id(message) in memory.interrupted,
            }
            if role == "assistant":
                item["parts"] = memory.parts_for(message, text) if memory is not None else []
            elif role == "user":
                item["speeches"] = memory.speeches.get(id(message), []) if memory else []
            op = context_op_of(message)
            if op is not None:
                item["context_op"] = op
            items.append(item)
        for n, call in enumerate(message.get("tool_calls") or [], 1):
            function = call.get("function", {})
            names[call.get("id", "")] = function.get("name")
            call_item: dict[str, Any] = {
                "type": "function_call",
                "id": f"{key}/fnc_{n}" if key is not None else None,
                "name": function.get("name"),
                "arguments": function.get("arguments"),
                "call_id": call.get("id"),
            }
            op = context_op_of(message) or context_op_of(call)
            if op is not None:
                call_item["context_op"] = op
            items.append(call_item)
    return items


__all__ = ["CALL", "IN_PROGRESS", "SPEECH", "Memory", "summarize"]
