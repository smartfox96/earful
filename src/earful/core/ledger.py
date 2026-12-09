"""Append-only event ledger, its normalizer and its hash."""

from __future__ import annotations

import dataclasses
import datetime
import decimal
import enum
import hashlib
import json
import math
import os
import re
import uuid
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

SCHEMA = "earful.ledger/2"
SCHEMA_MINOR = 0  # the newest revision (docs/ledger.md, Versioning)
LAST_READER = {"earful.ledger/1": "0.3.3"}  # the last Earful release that reads each older format

# Who observed the event. The checker treats these as independent witnesses.
SOURCES = ("world", "llm", "sink", "backend", "application", "framework", "harness")

# Each part of Earful that records a run, and the event kinds it records.
WITNESSES: dict[str, tuple[str, ...]] = {
    "user": (
        "user.origin",
        "user.vad_start",
        "user.vad_end",
        "user.transcript_interim",
        "user.transcript_final",
        "user.hangup",
        "provider.fault_injected",
    ),
    "voice": ("tts.synthesized",),
    "model": ("llm.request", "llm.response", "realtime.truncated"),
    "memory": ("memory.committed",),
    "tools": ("tool.called", "tool.returned", "tool.raised", "tool.cancelled"),
    "sink": (
        "sink.pause",
        "sink.resume",
        "sink.clear",
        "sink.flush",
        "playout.started",
        "playout.paused",
        "playout.resumed",
        "playout.finished",
    ),
    "backend": (
        "http.requested",
        "http.client_closed",
        "effect.requested",
        "effect.committed",
        "effect.deduplicated",
        "effect.failed",
        "effect.timed_out",
    ),
    "application": ("app.raised", "app.config_changed"),
    "framework": (),  # fw.* kinds, whatever the framework emits
}
HARNESS_KINDS = ("run.start", "history.final", "run.end")

# Random identifiers such as livekit's shortuuid: a prefix ending in "_", then 12 hex digits.
DEFAULT_ID_PATTERN = re.compile(r"\b([A-Za-z][A-Za-z_]*_)[0-9a-f]{12}\b")
# Where a framework's own identifier is recorded: a chat item's id and a speech's.
FRAMEWORK_ID_FIELDS = ("id", "speech_id")
_LISTS_CONTEXT_ITEMS = ("llm.request", "history.final", "memory.committed")


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def same_value(a: Any, b: Any) -> bool:
    """Equality of parsed JSON values: ``bool`` never equals ``int`` or ``float``."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return len(a) == len(b) and all(k in b and same_value(v, b[k]) for k, v in a.items())
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same_value(x, y) for x, y in zip(a, b))
    return bool(a == b)


def _key_norm(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {k: _key_norm(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_key_norm(v) for v in value]
    return value


_VIRTUAL_ISO_RE = re.compile(
    r"^2023-11-1[45][T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$"
)
_VIRTUAL_EPOCH_STR_RE = re.compile(r"^1700\d{6,15}(?:\.\d+)?$")
_VIRTUAL_EPOCH_RANGES = (
    (1_700_000_000, 1_701_000_000),  # seconds around virtual epoch
    (1_700_000_000_000, 1_701_000_000_000),  # milliseconds
    (1_700_000_000_000_000, 1_701_000_000_000_000),  # microseconds
    (1_700_000_000_000_000_000, 1_701_000_000_000_000_000),  # nanoseconds
)


def normalize_payload(val: Any) -> Any:
    """Replace virtual wall-clock timestamps in an effect payload with a constant placeholder."""
    if isinstance(val, dict):
        return {k: normalize_payload(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [normalize_payload(v) for v in val]
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        for lo, hi in _VIRTUAL_EPOCH_RANGES:
            if lo <= val < hi:
                return "<virtual-timestamp>"
        return val
    if isinstance(val, str) and (_VIRTUAL_ISO_RE.match(val) or _VIRTUAL_EPOCH_STR_RE.match(val)):
        return "<virtual-timestamp>"
    return val


def value_key(value: Any) -> str:
    """Canonical grouping key for parsed JSON values that agrees with ``same_value``."""
    return _canonical(_key_norm(value))


def same_json_text(a: Any, b: Any) -> bool:
    """Whether two serialized JSON strings (or values) hold equal parsed values."""
    if isinstance(a, str) and isinstance(b, str):
        if a == b:
            return True
        try:
            return same_value(json.loads(a), json.loads(b))
        except ValueError:
            return False
    return same_value(a, b)


def canonical_json_text(value: Any) -> Any:
    """Canonical string key for a JSON-encoded text field, or the value unchanged."""
    if isinstance(value, str):
        try:
            return value_key(json.loads(value))
        except ValueError:
            return value
    return value


def json_value(value: Any, _within: frozenset[int] = frozenset()) -> Any:
    """``value`` as JSON can hold it. Dates, times, decimals, UUIDs and enums carry their
    ISO or value text with a ``__type__`` tag, and sets are sorted canonically. Anything else,
    a float that is not a number and a value that holds itself included, becomes
    ``{"unrepresentable": <type>}``, since a default ``repr`` would put a memory address in
    the ledger. Colliding stringified dict keys (such as ``1`` and ``"1"``) raise
    ``ValueError``."""
    unrepresentable = {"unrepresentable": type(value).__name__}
    if isinstance(value, enum.Enum):
        return {
            "__type__": "enum",
            "enum": type(value).__name__,
            "value": json_value(value.value, _within),
        }
    if isinstance(value, datetime.datetime):
        return {"__type__": "datetime", "value": value.isoformat()}
    if isinstance(value, datetime.date):
        return {"__type__": "date", "value": value.isoformat()}
    if isinstance(value, datetime.time):
        return {"__type__": "time", "value": value.isoformat()}
    if isinstance(value, decimal.Decimal):
        if not value.is_finite():
            return unrepresentable
        return {"__type__": "decimal", "value": str(value)}
    if isinstance(value, uuid.UUID):
        return {"__type__": "uuid", "value": str(value)}
    if isinstance(value, float) and not math.isfinite(value):
        return unrepresentable
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if id(value) in _within:
        return unrepresentable
    within = _within | {id(value)}
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if key in out:
                raise ValueError(f"duplicate JSON key {key!r} after stringifying dict keys")
            out[key] = json_value(v, within)
        return out
    if isinstance(value, (list, tuple)):
        return [json_value(v, within) for v in value]
    if isinstance(value, (set, frozenset)):
        items = [json_value(v, within) for v in value]
        items.sort(key=value_key)
        return {"__type__": type(value).__name__, "value": items}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        # Field by field: ``asdict`` deep-copies each value, and a lock cannot be copied.
        fields = dataclasses.fields(value)
        return {f.name: json_value(getattr(value, f.name), within) for f in fields}
    dump = getattr(value, "model_dump", None)  # pydantic models
    if callable(dump):
        try:
            return json_value(dump(mode="json"), within)
        except Exception:  # noqa: BLE001 - a model that cannot write itself out
            return unrepresentable
    return unrepresentable


_ADDRESS = re.compile(r"\b0x[0-9a-fA-F]{4,}\b")


def without_addresses(text: str) -> str:
    """``text`` with each memory address, as a default ``repr`` writes one, as ``0x#``."""
    return _ADDRESS.sub("0x#", text)


def run_id(header: dict[str, Any]) -> str:
    """The identity of a run: a digest of everything ``run.start`` declares."""
    return "run-" + hashlib.sha256(_canonical(header).encode("ascii")).hexdigest()[:16]


def session_scope(header: dict[str, Any]) -> str:
    """Framework support and the scripted session or pipeline that supplied the evidence."""
    framework = header.get("framework")
    scenario = header.get("scenario")
    if not isinstance(framework, dict):
        return ""
    session = scenario.get("session") if isinstance(scenario, dict) else None
    lines = []
    if framework.get("support") == "untested":
        lines.append(
            f"Untested framework release: {framework.get('name')} {framework.get('version')}."
        )
    if framework.get("name") == "pipecat-ai" and isinstance(session, dict):
        substituted = scenario.get("substituted") if isinstance(scenario, dict) else None
        if isinstance(substituted, dict) and substituted:
            names = ", ".join(f"{k}={v}" for k, v in sorted(substituted.items()))
            lines.append(f"Earful ran the Pipecat entrypoint with substituted services ({names}).")
        else:
            options = session.get("extra_options")
            custom = isinstance(options, dict) and "pipeline" in options
            pipeline = "the case's pipeline factory" if custom else "Earful's standard pipeline"
            lines.append(
                f"Earful ran the case's bot with {pipeline}, scripted recognition, model "
                "replies and voice. Application entry code was not run."
            )
    if framework.get("name") == "livekit-agents" and isinstance(session, dict):
        substituted = scenario.get("substituted") if isinstance(scenario, dict) else None
        if isinstance(substituted, dict) and substituted:
            names = ", ".join(f"{k}={v}" for k, v in sorted(substituted.items()))
            lines.append(f"Earful ran the LiveKit entrypoint with substituted providers ({names}).")
        elif "turn_detection" in session and session["turn_detection"] is None:
            lines.append(
                "Earful built the session with scripted speech recognition, model replies, "
                "speech synthesis and silence-based turn detection. "
                "Application entry code was not run."
            )
    return " ".join(lines)


class Ledger:
    """Ordered list of events. ``seq`` is assigned on append and is the total order.
    ``append`` snapshots its data as JSON and raises ``TypeError`` for data JSON cannot hold."""

    def __init__(
        self,
        clock_us: Callable[[], int],
        *,
        run: str | None = None,
        buffer_before_start: bool = False,
    ) -> None:
        self._clock_us = clock_us
        self.run = run  # set by run.start unless given
        self.events: list[dict[str, Any]] = []
        self._before_start: list[dict[str, Any]] | None = [] if buffer_before_start else None

    def flush_pre_start(self) -> None:
        """Publish setup events after the scenario header, in their original order."""
        for event in self._before_start or ():
            self.append(event["source"], event["kind"], **event["data"])
        self._before_start = None

    def now_us(self) -> int:
        """The time an event recorded now would carry."""
        return self._clock_us()

    def append(self, source: str, kind: str, /, **data: Any) -> dict[str, Any]:
        if source not in SOURCES:
            raise ValueError(f"unknown ledger source: {source}")
        try:
            snapshot = json.loads(json.dumps(data, allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise TypeError(f"{kind}: event data must be plain JSON ({exc})") from exc
        if self.events and self.events[-1]["kind"] == "run.end":
            raise ValueError(f"{kind}: the ledger has ended; nothing follows run.end")
        if kind == "run.start" and self.run is None:
            self.run = run_id(snapshot)
        if self.run is None and self._before_start is None:
            raise ValueError("the first event of a ledger must be run.start")
        event = {
            "schema": SCHEMA,
            "run": self.run,
            "seq": len(self.events),
            "t_us": self._clock_us(),
            "source": source,
            "kind": kind,
            "data": snapshot,
        }
        if self.run is None and self._before_start is not None:
            self._before_start.append(event)
        else:
            self.events.append(event)
        return event

    def of(self, source: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        return [
            e
            for e in self.events
            if (source is None or e["source"] == source) and (kind is None or e["kind"] == kind)
        ]


def normalize(
    events: Iterable[dict[str, Any]], id_pattern: re.Pattern[str] = DEFAULT_ID_PATTERN
) -> list[str]:
    """Canonical JSON lines, with the framework's random identifiers replaced by
    first-appearance ordinals. Everything else, application data included, is as recorded."""
    ordinals: dict[str, str] = {}
    counters: dict[str, int] = {}

    def _ordinal(match: re.Match[str]) -> str:
        raw = match.group(0)
        if raw not in ordinals:
            prefix = match.group(1)
            counters[prefix] = counters.get(prefix, 0) + 1
            ordinals[raw] = f"{prefix}#{counters[prefix]}"
        return ordinals[raw]

    def _replaced(value: Any, is_id: bool = False) -> Any:
        if isinstance(value, dict):
            # In the order the line is written, so that ordinals follow first appearance.
            return {k: _replaced(value[k], k in FRAMEWORK_ID_FIELDS) for k in sorted(value)}
        if isinstance(value, list):
            return [_replaced(v, is_id) for v in value]
        return id_pattern.sub(_ordinal, value) if is_id and isinstance(value, str) else value

    def _holds_ids(event: Any) -> bool:
        if not isinstance(event, dict):
            return False  # a line that is no event is written as it is
        return event.get("source") in ("framework", "application") or event.get("kind") in (
            _LISTS_CONTEXT_ITEMS
        )

    return [_canonical(_replaced(e) if _holds_ids(e) else e) for e in events]


def ledger_hash(events: Iterable[dict[str, Any]]) -> str:
    digest = hashlib.sha256()
    for line in normalize(events):
        digest.update(line.encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def write_jsonl(
    events: Iterable[dict[str, Any]], path: str | os.PathLike[str], *, normalized: bool = False
) -> None:
    """Write a ledger file, one event per line. ``normalized`` writes the form that is hashed."""
    events = list(events)
    lines = normalize(events) if normalized else [_canonical(e) for e in events]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="ascii")


def _refuse_constant(token: str) -> Any:
    raise ValueError(f"invalid JSON constant {token!r}")


def read_jsonl(path: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """The events of a ledger file, in order."""
    text = Path(path).read_text(encoding="utf-8-sig")
    out: list[dict[str, Any]] = []
    for line_no, raw in enumerate(text.split("\n"), 1):
        line = raw.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line, parse_constant=_refuse_constant))
        except ValueError as exc:
            raise ValueError(f"line {line_no}: {exc}") from exc
    return out


def compare_view(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ledger without the fields that differ between framework releases whatever the
    behaviour: the release and the run id derived from it."""
    view = []
    for event in events:
        event = {k: v for k, v in event.items() if k != "run"}
        if event["kind"] == "run.start":
            event["data"] = {k: v for k, v in event["data"].items() if k != "framework"}
        view.append(event)
    return view


def first_difference(a: list[str], b: list[str]) -> tuple[int, str | None, str | None] | None:
    """Index and content of the first differing normalized line, or None if identical."""
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return i, x, y
    if len(a) != len(b):
        i = min(len(a), len(b))
        return i, (a[i] if i < len(a) else None), (b[i] if i < len(b) else None)
    return None
