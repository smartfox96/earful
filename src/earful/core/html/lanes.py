from __future__ import annotations

from typing import Any

from .model import _clip, _e, _int, _json, _list, _n, _order, _Pair, _sec, _str, _w
from .primitives import _Item, _Lane, _lower, _Sub, _TimelineCanvas


class _ConversationLanes(_TimelineCanvas):
    def user(self) -> _Lane:
        run = self.run
        lane = _Lane(
            "user",
            "User (VAD / STT)",
            "The scripted user. Speech bars are the true times the scenario declares. "
            "The VAD and the recognizer are scripted providers.",
        )
        speech = _Sub("speech, as scripted", 20, empty="the scenario declares no speech")
        reports = _Sub("VAD reports", 20)
        finals = _Sub("final transcript", 20)
        if run.origin is not None:
            speech.items.append(
                self.flag(run.origin, "origin", "", "c-user", "The axis starts here")
            )
            speech.items += [self._speech(s) for s in run.speeches]
        elif run.speeches:
            speech.empty = "no user.origin in this ledger, so the true speech times are unknown"
        for number in sorted(run.speech_events):
            events = run.speech_events[number]
            first, last = events.get("user.vad_start"), events.get("user.vad_end")
            if first is not None:
                reports.items.append(self.flag(first, f"start, speech {number}", "rise", "c-user"))
            if last is not None:
                reports.items.append(self.flag(last, f"end, speech {number}", "fall", "c-user"))
            final = events.get("user.transcript_final")
            if final is not None:
                shown = f'"{_clip(_str(final.data, "text"), 56)}"'
                finals.items.append(self.flag(final, shown, "dot", "c-user"))
        lane.subs = [speech, reports, finals]
        if run.interims:
            interim = _Sub("interim transcripts", 20)
            for ev in run.interims:
                label = f'speech {_int(ev.data, "speech")}: "{_clip(_str(ev.data, "text"), 56)}"'
                interim.items.append(self.flag(ev, label, "dot", "c-user"))
            lane.subs.append(interim)
        if run.faults_injected:
            faults = _Sub("provider faults", 20)
            for ev in run.faults_injected:
                label = f"{_str(ev.data, 'of')} #{_int(ev.data, 'nth')}"
                if (us := _int(ev.data, "us")) is not None:
                    label += f" {_sec(us)}"
                if detail := _str(ev.data, "detail"):
                    label += f" ({_clip(detail, 56)})"
                faults.items.append(self.flag(ev, label, "x", "c-fail"))
            lane.subs.append(faults)
        windows = _Sub(
            "failure window",
            20,
            hint="How far a speech can move while the reduced case still breaks the rule.",
        )
        if self.manifest is not None and self.is_minimal and run.origin is not None:
            found = [self._window(w) for w in _list(self.manifest, "windows")]
            windows.items = [item for item in found if item is not None]
        if windows.items:
            lane.subs.append(windows)
        return lane

    def _speech(self, s: dict[str, Any]) -> _Item:
        base = self.run.base
        x0, x1 = self.x(base + s["start_us"]), self.x(base + s["end_us"])
        tags = [f"speech {s['speech']}"]
        if not _str(s, "transcript"):
            tags.append("noise")
        if s.get("backchannel") is True:
            tags.append("backchannel")
        if s.get("expects_reply") is False and _str(s, "transcript"):
            tags.append("no reply expected")
        tags += [f"retires {_clip(r, 24)}" for r in _list(s, "retires")]
        label = ", ".join(tags)
        tip = (
            f"Speech {s['speech']}, declared in run.start: "
            f"{_sec(s['start_us'])} to {_sec(s['end_us'])}. "
            f"Transcript: {_str(s, 'transcript') or '(none, noise)'}"
        )

        def draw(y: float) -> str:
            return (
                f"<g><title>{_e(tip)}</title>"
                f'<rect class="speech" x="{_n(x0)}" y="{_n(y + 5)}" '
                f'width="{_n(max(x1 - x0, 2))}" height="10" rx="2"/>'
                f"{self.text(x1 + 6, y + 14, label)}</g>"
            )

        return _Item(x0, x1 + 6 + _w(label), draw)

    def _window(self, window: Any) -> _Item | None:
        name = _str(window, "variable")
        lo, hi = _int(window, "lo_us"), _int(window, "hi_us")
        if not name.startswith("speech.position ") or lo is None or hi is None:
            return None
        x0, x1 = self.x(self.run.base + lo), self.x(self.run.base + hi)
        label = f"speech {_clip(name.split()[-1], 6)} can start from {_sec(lo)} to {_sec(hi)}"
        tip = (
            f"{name}: the rule breaks at every start from {_sec(lo)} to {_sec(hi)}. "
            f"Below that: {_str(window, 'lo_end', '?')}. Above: {_str(window, 'hi_end', '?')}."
        )

        def draw(y: float) -> str:
            return (
                f"<g><title>{_e(tip)}</title>"
                f'<path class="window" d="M{_n(x0)} {_n(y + 5)}v10M{_n(x1)} {_n(y + 5)}v10'
                f'M{_n(x0)} {_n(y + 10)}H{_n(x1)}"/>'
                f"{self.text(x1 + 6, y + 14, label, 't t2')}</g>"
            )

        return _Item(x0 - 1, x1 + 6 + _w(label), draw)

    def model(self) -> _Lane:
        lane = _Lane(
            "model",
            "Model (LLM)",
            "The scripted model. A bar runs from the request to the end of generation. "
            "The hatched part is the wait for the first token.",
        )
        calls = _Sub("calls", 34, empty="no model call")
        for number in sorted(self.run.calls, key=_order):
            item = self._call(self.run.calls[number])
            if item is not None:
                calls.items.append(item)
        lane.subs = [calls]
        if self.run.truncations:
            truncated = _Sub("realtime truncations", 20)
            for ev in self.run.truncations:
                label = f"{_str(ev.data, 'item_id')}: {_int(ev.data, 'audio_end_ms')} ms"
                for key in ("call", "utterance"):
                    if (number := _int(ev.data, key)) is not None:
                        label += f", {key} {number}"
                truncated.items.append(self.flag(ev, label, "torn", "c-model"))
            lane.subs.append(truncated)
        if self.run.commits:
            commits = _Sub("memory commits", 20)
            for ev in self.run.commits:
                items = [ev.data["item"]] if "item" in ev.data else _list(ev.data, "items")
                labels = [
                    f"{_str(item, 'role')}: {_clip(_str(item, 'text'), 56)}"
                    + (" [interrupted]" if item.get("interrupted") is True else "")
                    for item in items
                    if isinstance(item, dict)
                ]
                commits.items.append(self.flag(ev, ", ".join(labels), "diamond", "c-model"))
            lane.subs.append(commits)
        return lane

    def _call(self, pair: _Pair) -> _Item | None:
        asked, answer = pair.start, pair.outcome
        anchor = asked or answer
        if anchor is None or anchor.t is None:
            return None
        x0 = self.x(anchor.t)
        first = end = x0
        line1, line2 = f"call {pair.number}", "no response in the ledger"
        if answer is not None and answer.t is not None:
            d = answer.data
            ttft, duration = _int(d, "ttft_us") or 0, _int(d, "duration_us") or 0
            first = self.x(answer.t + max(ttft, 0))
            end = max(first, self.x(answer.t + max(duration, 0)))
            reply = _str(d, "text")
            line1 += f' "{_clip(reply, 52)}"' if reply.strip() else " (no text)"
            parts = [f"first token +{_sec(ttft)}, end +{_sec(duration)}"]
            for tool_call in _list(d, "tool_calls"):
                name = _clip(_str(tool_call, "name", "?"), 28)
                arguments = tool_call.get("arguments", "") if isinstance(tool_call, dict) else ""
                parts.append(f"calls {name}({_clip(arguments, 32)})")
            for claim in _list(d, "claims"):
                parts.append(
                    f"claims {_clip(_str(claim, 'intent', '?'), 28)} "
                    f"(words {_int(claim, 'first_word')} to {_int(claim, 'last_word')})"
                )
            line2 = "; ".join(parts)
        width = max(_w(line1), _w(line2))

        def draw(y: float) -> str:
            out = ""
            if asked is not None:
                out += self.start(asked, x0, y, "c-model", "The context the model was shown")
            if answer is None:
                return out + self.text(x0 + 6, y + 13, f"{line1}: {line2}", "t t2")
            inner = self.hit(answer, x0, y + 1, end - x0 + 8 + width, 30)
            inner += (
                f'<rect class="wait-model" x="{_n(x0)}" y="{_n(y + 4)}" '
                f'width="{_n(max(first - x0, 0))}" height="12"/>'
                f'<rect class="gen" x="{_n(first)}" y="{_n(y + 4)}" '
                f'width="{_n(max(end - first, 2))}" height="12" rx="2"/>'
                f'<line class="tick-model" x1="{_n(first)}" x2="{_n(first)}" '
                f'y1="{_n(y + 2)}" y2="{_n(y + 18)}"/>'
            )
            inner += self.text(end + 7, y + 13, line1)
            inner += self.text(end + 7, y + 26, line2, "t t2")
            return out + self.a(
                answer, inner, "The tick is the first token. The bar ends when generation ends"
            )

        return _Item(x0 - 11, end + 8 + width, draw)

    def tools(self) -> _Lane:
        run = self.run
        lane = _Lane(
            "tools",
            "Tools / backend",
            "The tool witness and a fake backend. A tool returning and a write committing "
            "are separate events.",
        )
        invocations = _Sub("tool calls", 34, empty="no tool was called")
        writes = _Sub("backend writes", 34, empty="no write was requested")
        effects = run.effect_badges
        for number in sorted(run.tools, key=_order):
            pair = run.tools[number]
            called, done = pair.start, pair.outcome
            if called is None:
                continue
            name = _str(called.data, "name", "?")
            arguments = _clip(_json(called.data.get("arguments")), 40)
            line1 = f"tool {number} {_clip(name, 30)}({arguments})"
            if badge := effects.get(name):
                line1 += f" {badge}"
            if done is None:
                glyph, line2 = "", "no outcome in the ledger"
            elif done.kind == "tool.returned":
                glyph = "stop"
                line2 = f"returned {_clip(_json(done.data.get('output')), 60)}"
                if done.data.get("expects_reply") is False:
                    line2 += " (asks for no reply)"
            elif done.kind == "tool.raised":
                glyph = "x"
                line2 = _clip(
                    f"raised {_str(done.data, 'error', '?')}: {_str(done.data, 'message')}", 70
                )
            else:
                glyph, line2 = "open", "cancelled before it returned"
            solid = done is not None and done.kind != "tool.cancelled"
            invocations.items.append(self._interval(pair, glyph, line1, line2, "tool", solid))

        for number in sorted(run.writes, key=_order):
            pair = run.writes[number]
            asked, done = pair.start, pair.outcome
            if asked is None:
                continue
            d = asked.data
            line1 = f"write {number} for {_clip(_str(d, 'intent', '?'), 30)}"
            if d.get("key") is not None:
                line1 += f", key {_clip(d.get('key'), 20)}"
            if d.get("tool") is not None:
                line1 += f", asked by tool {_clip(d.get('tool'), 8)}"
            if done is None:
                glyph, line2 = "", "no outcome in the ledger"
            elif done.kind == "effect.committed":
                glyph = "diamond"
                line2 = (
                    f"committed, receipt {_clip(done.data.get('receipt'), 20)}, "
                    f"effect {_clip(done.data.get('count_for_intent'), 6)} for this intent"
                )
            elif done.kind == "effect.deduplicated":
                glyph = "diamond-o"
                line2 = (
                    "deduplicated, the key had committed: "
                    f"receipt {_clip(done.data.get('receipt'), 20)}"
                )
            else:
                glyph, line2 = "x", "failed: the backend rejected it, nothing committed"
            writes.items.append(
                self._interval(pair, glyph, line1, line2, "write", done is not None)
            )
            gave_up = pair.timed_out
            if gave_up is not None:
                after = _int(gave_up.data, "after_us")
                waited = f" after {_sec(after)}" if after is not None else ""
                item = self.flag(
                    gave_up,
                    f"caller of write {number} timed out{waited}",
                    "clock",
                    "c-tool",
                    "What the caller was told. The outcome of the write is separate",
                )
                writes.items.append(_Item(item.x0, item.x1, _lower(item.draw, 7)))
        lane.subs = [invocations, writes]
        if run.http_requests:
            requests = _Sub("HTTP requests", 20)
            for ev in run.http_requests:
                d = ev.data
                if ev.kind == "http.client_closed":
                    label = f"http {_int(d, 'request')}: client closed"
                    requests.items.append(self.flag(ev, label, "x", "c-tool"))
                    continue
                method = _clip(_str(d, "method"), 16)
                label = f"http {_int(d, 'request')}: {method} {_clip(_str(d, 'url'), 72)}"
                if intent := _str(d, "intent"):
                    label += f" -> {_clip(intent, 32)}"
                if (tool := _int(d, "tool")) is not None:
                    label += f" (tool {tool})"
                if (retry_of := _int(d, "retry_of")) is not None:
                    client = _clip(_str(d, "client") or "client", 28)
                    label += f" [retry of http {retry_of} by {client}]"
                requests.items.append(self.flag(ev, label, "dot", "c-tool"))
            lane.subs.append(requests)
        return lane
