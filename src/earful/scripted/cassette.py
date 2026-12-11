"""Record model replies and replay them from a portable JSON cassette."""

from __future__ import annotations

import contextlib
import json
import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from .env import VIRTUAL_ENV_DEFAULTS, is_proxy_env
from .model import Claim, Policy, Reply, ToolCall
from .openai_chat import openai_chat_completer
from .patches import Patches
from .playbook import Context, NoRule
from .socket_guard import allow_live_sockets

SCHEMA = "earful.cassette/1"
SCHEMA_MINOR = 0
_IDS = {"id", "call_id", "speeches", "parts"}
_RECEIPT = re.compile(r"\bR\d+\b")
Claims = Mapping[str, Sequence[str]] | Callable[[Context, Reply], Sequence[str | Claim]]


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def canonicalize_context(
    items: Iterable[Mapping[str, Any]], *, normalize_receipts: bool = False
) -> list[dict[str, Any]]:
    """Make context summaries independent of framework identifiers and JSON key order."""
    out = []
    for item in items:
        clean = {name: value for name, value in item.items() if name not in _IDS}
        if isinstance(clean.get("text"), str):
            clean["text"] = " ".join(clean["text"].split())
        if clean.get("type") == "function_call":
            args = clean.get("arguments") or "{}"
            try:
                clean["arguments"] = _canonical(json.loads(args))
            except (ValueError, TypeError):
                clean["arguments"] = args.strip() if isinstance(args, str) else _canonical(args)
        if normalize_receipts:
            for field in ("text", "output"):
                if isinstance(clean.get(field), str):
                    clean[field] = _RECEIPT.sub("R#", clean[field])
        out.append(clean)
    return out


_PUNCT = ".,!?;:\"'()[]“”‘’—–…"
_TYPO = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "—": "-", "–": "-", "…": "..."})


def _norm_word(token: str) -> str:
    return token.translate(_TYPO).strip(_PUNCT).casefold()


def _claims(items: list[dict[str, Any]], answer: Reply, spec: Claims | None) -> Reply:
    if answer.claims or not answer.text.strip() or spec is None:
        return answer
    if callable(spec):
        inferred = tuple(
            Claim(c) if isinstance(c, str) else c for c in spec(Context.of(items), answer)
        )
    else:
        words = answer.text.split()
        # Match phrases at word boundaries while retaining the exact audible word indices.
        heard = [_norm_word(word) for word in words]
        inferred = tuple(
            Claim(intent, start, start + len(phrase) - 1)
            for intent, phrases in spec.items()
            for phrase in dict.fromkeys(
                tuple(w for w in (_norm_word(tok) for tok in p.split()) if w)
                for p in ((phrases,) if isinstance(phrases, str) else phrases)
            )
            if phrase
            for start in range(len(heard) - len(phrase) + 1)
            if heard[start : start + len(phrase)] == list(phrase)
        )
    return replace(answer, claims=inferred)


def _load_reply(raw: Any) -> Reply:
    if not isinstance(raw, dict) or not isinstance(raw["text"], str):
        raise TypeError("reply must have text")
    tools = tuple(ToolCall(t["name"], t["arguments"]) for t in raw["tool_calls"])
    if any(
        not isinstance(t.name, str) or not t.name or not isinstance(t.arguments, str) for t in tools
    ):
        raise ValueError("tool calls must have a name and JSON arguments")
    claims = tuple(Claim(**claim) for claim in raw.get("claims", ()))
    reply = Reply(raw["text"], tools, raw["ttft"], raw["duration"], claims)
    reply.check_timing()
    words = len(reply.text.split())
    if any(
        not isinstance(c.intent, str)
        or not c.intent
        or type(c.first_word) is not int
        or (c.last_word is not None and type(c.last_word) is not int)
        or not 0 <= c.first_word <= (words - 1 if c.last_word is None else c.last_word) < words
        for c in claims
    ):
        raise ValueError("claim spans must fit the reply text")
    return reply


class RecordedModel:
    """A policy that replays cassette replies and can delegate unrecorded contexts."""

    def __init__(
        self,
        path: str | Path,
        *,
        fallback: Policy | None = None,
        claims: Claims | None = None,
        normalize_receipts: bool = True,
    ) -> None:
        self.path = Path(path)
        self.fallback = fallback
        self.claims = claims
        self.normalize_receipts = normalize_receipts
        self._loaded = False
        self._load_error: ValueError | None = None
        self._exact: dict[str, Reply] = {}
        self._structural: dict[str, Reply] = {}
        if self.path.exists():
            try:
                self._load()
            except ValueError as exc:
                self._load_error = exc

    @classmethod
    def from_file(
        cls,
        path: str | Path,
        *,
        fallback: Policy | None = None,
        claims: Claims | None = None,
        normalize_receipts: bool = True,
    ) -> RecordedModel:
        return cls(path, fallback=fallback, claims=claims, normalize_receipts=normalize_receipts)

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
                raise ValueError(f"expected {SCHEMA}")
            if type(raw.get("schema_minor")) is not int or raw["schema_minor"] != SCHEMA_MINOR:
                raise ValueError(f"unsupported schema_minor {raw.get('schema_minor')!r}")
            if not isinstance(raw.get("model"), str) or not isinstance(raw.get("entries"), list):
                raise TypeError("expected a model name and an entries list")
            for entry in raw["entries"]:
                context = entry["context"]
                if not isinstance(context, list) or any(
                    not isinstance(item, dict) or not isinstance(item.get("type"), str)
                    for item in context
                ):
                    raise ValueError("entry context must be a list of items with a type")
                answer = _load_reply(entry["reply"])
                exact = _canonical(canonicalize_context(context))
                structural = _canonical(canonicalize_context(context, normalize_receipts=True))
                self._exact.setdefault(exact, answer)
                self._structural.setdefault(structural, answer)
        except KeyError as exc:
            raise ValueError(f"invalid cassette {self.path}: missing field {exc}") from exc
        except (ValueError, TypeError) as exc:
            raise ValueError(f"invalid cassette {self.path}: {exc}") from exc
        self._loaded = True
        self._load_error = None

    def __call__(self, items: list[dict[str, Any]]) -> Reply:
        if self._load_error is not None:
            raise self._load_error
        if not self._loaded:
            if not self.path.exists():
                raise FileNotFoundError(
                    f"cassette {str(self.path)!r} does not exist; run earful record first"
                )
            self._load()
        answer = self._exact.get(_canonical(canonicalize_context(items)))
        if answer is None and self.normalize_receipts:
            answer = self._structural.get(
                _canonical(canonicalize_context(items, normalize_receipts=True))
            )
        if answer is not None:
            return _claims(items, answer, self.claims)
        if self.fallback is not None:
            return self.fallback(items)
        context = Context.of(items)
        raise NoRule(
            f"cassette {str(self.path)!r} has no recorded reply for context with latest user "
            f"turn {context.last_user_turn!r} and {len(context.tool_results)} tool result(s); "
            "supply fallback=... or run earful record"
        )


@contextlib.contextmanager
def _live_host_env(host_env: dict[str, str]) -> Iterator[None]:
    """Temporarily restore host proxy variables and real provider keys during live recording."""
    own = Patches()
    try:
        for key, value in host_env.items():
            if is_proxy_env(key) or key in VIRTUAL_ENV_DEFAULTS:
                own.setitem(os.environ, key, value)
        for key in VIRTUAL_ENV_DEFAULTS:
            if key not in host_env and os.environ.get(key) == VIRTUAL_ENV_DEFAULTS[key]:
                own.delitem(os.environ, key)
        yield
    finally:
        own.undo()


class CassetteRecorder:
    """Use a completer during a run and save the replies it supplied."""

    def __init__(
        self,
        completer: Policy,
        *,
        claims: Claims | None = None,
        model_name: str = "live-llm",
        host_env: Mapping[str, str] | None = None,
    ) -> None:
        self.completer = completer
        self.claims = claims
        self.model_name = model_name
        self._host_env = dict(os.environ) if host_env is None else dict(host_env)
        self.entries: list[dict[str, Any]] = []
        self._replies: dict[str, Reply] = {}

    def __call__(self, items: list[dict[str, Any]]) -> Reply:
        context = canonicalize_context(items)
        exact = _canonical(context)
        if exact not in self._replies:
            with allow_live_sockets(), _live_host_env(self._host_env):
                raw_reply = self.completer(items)
            answer = _claims(items, raw_reply, self.claims)
            # Tool IDs are assigned by the adapter on each request, including repeated contexts.
            answer = replace(
                answer, tool_calls=tuple(replace(t, call_id=None) for t in answer.tool_calls)
            )
            answer.check_timing()
            recorded = asdict(answer)
            for tool in recorded["tool_calls"]:
                tool.pop("call_id")
            self.entries.append({"context": context, "reply": recorded})
            self._replies[exact] = answer
        return self._replies[exact]

    def save(self, path: str | Path) -> Path:
        """Write the cassette, replacing any previous recording after serialization succeeds."""
        target = Path(path)
        raw = {
            "schema": SCHEMA,
            "schema_minor": SCHEMA_MINOR,
            "model": self.model_name,
            "entries": self.entries,
        }
        document = json.dumps(raw, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent, prefix=f".{target.name}.", delete=False
        ) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(document)
                stream.close()
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        return target


__all__ = ["CassetteRecorder", "RecordedModel", "canonicalize_context", "openai_chat_completer"]
