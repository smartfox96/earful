"""Human-readable descriptions of what each declared fault hit in a run."""

from __future__ import annotations

from typing import Any

from . import case as cases
from .unicode import has_transcript

Event = dict[str, Any]


def _preview(text: str, limit: int = 36) -> str:
    clean = " ".join(text.split())
    return clean if len(clean) <= limit else clean[: limit - 3] + "..."


def fault_targets(events: list[Event]) -> tuple[str, ...]:
    """Describe in words what each declared fault hit in ``events``."""
    if not events or not isinstance(events[0], dict) or events[0].get("kind") != "run.start":
        return ()
    data = events[0].get("data")
    if not isinstance(data, dict):
        return ()
    scenario = data.get("scenario")
    if not isinstance(scenario, dict):
        return ()
    declared = scenario.get("faults") or ()
    if not declared:
        return ()

    speeches = scenario.get("speeches") or ()
    effects: dict[int, Event] = {}
    http_reqs: dict[int, Event] = {}
    responses: dict[int, Event] = {}
    utterances: dict[int, Event] = {}
    injected: dict[tuple[str, int], Event] = {}
    tools: dict[int, str] = {}
    for e in events:
        if not isinstance(e, dict):
            continue
        kind, d = e.get("kind"), e.get("data")
        if not isinstance(d, dict):
            continue
        if kind == "effect.requested" and isinstance(d.get("request"), int):
            effects[d["request"]] = e
        elif kind == "http.requested" and isinstance(d.get("request"), int):
            http_reqs[d["request"]] = e
        elif kind == "llm.response" and isinstance(d.get("call"), int):
            responses[d["call"]] = e
        elif kind == "tts.synthesized" and isinstance(d.get("utterance"), int):
            utterances[d["utterance"]] = e
        elif kind == "tool.called" and isinstance(d.get("tool"), int):
            tools[d["tool"]] = str(d.get("name", ""))
        elif kind == "provider.fault_injected":
            of, nth = d.get("of"), d.get("nth")
            if isinstance(of, str) and isinstance(nth, int):
                injected.setdefault((of, nth), e)

    out: list[str] = []
    for fault in declared:
        of, nth = fault["of"], fault["nth"]
        if of in cases.FAULT_KINDS:
            ev = effects.get(nth)
            if ev is None:
                out.append(f"{of} {nth}: not reached")
            else:
                ed = ev["data"]
                key_part = f", key {ed['key']!r}" if ed.get("key") else ""
                tool_name = tools.get(ed.get("tool")) if isinstance(ed.get("tool"), int) else None
                tool_part = f" via {tool_name}" if tool_name else ""
                out.append(
                    f"{of} {nth}: write {nth} for {ed['intent']!r}{key_part}{tool_part} "
                    f"at {ev['t_us']} us"
                )
        elif of in ("http.connection_reset", "http.connection_aborted"):
            inj = injected.get((of, nth))
            req = http_reqs.get(nth)
            if inj is None and req is None:
                out.append(f"{of} {nth}: not reached")
            elif req is not None:
                rd = req["data"]
                intent_part = f", intent {rd['intent']!r}" if rd.get("intent") else ""
                at = inj["t_us"] if inj is not None else req["t_us"]
                out.append(
                    f"{of} {nth}: HTTP request {nth} "
                    f"({rd.get('method', '')} {rd.get('url', '')}{intent_part}) at {at} us"
                )
            else:
                assert inj is not None
                out.append(f"{of} {nth}: HTTP request {nth} at {inj['t_us']} us")
        elif of == "http.connection_refused":
            inj = injected.get((of, nth))
            if inj is None:
                out.append(f"{of} {nth}: not reached")
            else:
                out.append(f"{of} {nth}: connection attempt {nth} refused at {inj['t_us']} us")
        elif of in cases.SPEECH_FAULT_KINDS:
            inj = injected.get((of, nth))
            if inj is None:
                out.append(f"{of} {nth}: not reached")
            else:
                idx = nth - 1
                if 0 <= idx < len(speeches):
                    text = speeches[idx].get("transcript", "")
                    what = (
                        f"speech {idx} ({_preview(text)!r})"
                        if has_transcript(text)
                        else f"speech {idx} (noise)"
                    )
                else:
                    what = f"turn {nth}"
                out.append(f"{of} {nth}: {what} at {inj['t_us']} us")
        elif of.startswith("llm."):
            inj = injected.get((of, nth))
            if inj is None:
                out.append(f"{of} {nth}: not reached")
            else:
                resp = responses.get(nth)
                snippet = _preview(resp["data"].get("text", "")) if resp is not None else ""
                what = f"model call {nth} ({snippet!r})" if snippet else f"model call {nth}"
                out.append(f"{of} {nth}: {what} at {inj['t_us']} us")
        elif of == "tts.reconnect_delay":
            inj = injected.get((of, nth))
            if inj is None:
                out.append(f"{of} {nth}: not reached")
            else:
                out.append(f"{of} {nth}: TTS reconnect {nth} at {inj['t_us']} us")
        elif of.startswith("tts."):
            inj = injected.get((of, nth))
            if inj is None:
                out.append(f"{of} {nth}: not reached")
            else:
                utt = utterances.get(nth)
                snippet = _preview(utt["data"].get("text", "")) if utt is not None else ""
                what = f"utterance {nth} ({snippet!r})" if snippet else f"utterance {nth}"
                out.append(f"{of} {nth}: {what} at {inj['t_us']} us")
        elif of in ("client.duplicate_write", "session.close_with_write_pending"):
            inj = injected.get((of, nth))
            if inj is None:
                out.append(f"{of} {nth}: not reached")
            else:
                ev = effects.get(nth)
                what = (
                    f"write {nth} for {ev['data']['intent']!r}"
                    if ev is not None
                    else f"write {nth}"
                )
                out.append(f"{of} {nth}: {what} at {inj['t_us']} us")
        else:
            inj = injected.get((of, nth))
            out.append(
                f"{of} {nth}: at {inj['t_us']} us"
                if inj is not None
                else f"{of} {nth}: not reached"
            )
    return tuple(out)


__all__ = ["fault_targets"]
