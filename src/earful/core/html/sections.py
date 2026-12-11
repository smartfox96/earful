from __future__ import annotations

import contextlib
from typing import Any

from ..checker import FAIL, NOT_EXERCISED, PASS, UNOBSERVABLE, Report, Verdict
from ..checker.labels import label_of
from ..temporal import Expectation
from .assembly import _Timeline
from .model import (
    CONTRACT_TITLES,
    FLAGS,
    _cells,
    _clip,
    _dict,
    _e,
    _Group,
    _instance,
    _int,
    _json,
    _list,
    _one_line,
    _plural,
    _Run,
    _sec,
    _Selections,
    _str,
)
from .primitives import _badge, _legend_marks


def _overall(report: Report | None, error: str) -> tuple[str, str, str]:
    if report is None:
        return "unchecked", "Not checked", f"The contracts could not be checked: {error}"
    if not report.valid:
        return (
            "invalid",
            "Invalid run",
            "This run is not valid evidence. No contract was checked, so there are no verdicts.",
        )
    by: dict[str, list[str]] = {}
    for name, result in report.results.items():
        by.setdefault(result.outcome, []).append(name)
    parts = []
    for outcome, phrase in (
        (FAIL, "failed"),
        (UNOBSERVABLE, "could not be decided (unobservable)"),
        (PASS, "passed"),
        (NOT_EXERCISED, "had no instance in this run (not exercised)"),
    ):
        if by.get(outcome):
            parts.append(f"{', '.join(by[outcome])} {phrase}.")
    sentence = " ".join(parts)
    if by.get(FAIL):
        return FAIL, "Failed", sentence
    if by.get(UNOBSERVABLE):
        return UNOBSERVABLE, "Unobservable", sentence
    if by.get(PASS):
        return PASS, "Passed", sentence
    return NOT_EXERCISED, "Not exercised", sentence


def _header(run: _Run, report: Report | None, error: str, title: str, digest: str) -> str:
    header = run.header
    framework = _dict(header, "framework")
    outcome, word, sentence = _overall(report, error)
    run_id = next((_str(ev.raw, "run") for ev in run.evs if _str(ev.raw, "run")), "")
    if run.origin is not None and run.origin.t is not None:
        origin = (
            f"user.origin at t_us {run.origin.t} (seq {run.origin.seq}). "
            "Axis time is t_us minus that."
        )
    else:
        origin = "No user.origin in this ledger. Axis time is virtual time."
    facts = [
        ("case", _str(header, "case") or "not stated"),
        ("seed", header.get("seed", "not stated")),
        (
            "framework",
            f"{_str(framework, 'name') or 'not stated'} {_str(framework, 'version')}".strip(),
        ),
        ("clock", _str(header, "clock") or "not stated"),
        ("run id", run_id or "not stated"),
        ("ledger hash", digest),
        ("events", f"{len(run.evs)}, over {_sec(run.t_hi - run.t_lo)}"),
        ("origin", origin),
    ]
    if run.end is not None:
        end = run.end.data
        if end.get("stalled") is True:
            facts.append(("stalled", _str(end, "stalled_reason") or "yes"))
        for key, label in (("pending", "left running"), ("unapplied", "unapplied")):
            if values := _list(end, key):
                facts.append((label, ", ".join(map(str, values))))
    if report is not None and report.session_scope:
        facts.append(("session", report.session_scope))
    rows = "".join(f"<div><dt>{_e(k)}</dt><dd>{_e(v)}</dd></div>" for k, v in facts)
    chips = ""
    if report is not None and report.valid:
        chips = '<p class="chips">' + "".join(
            f'<a class="chip" href="#c-{_e(name)}"><b>{_e(name)}</b> {_badge(result.outcome)}</a>'
            for name, result in report.results.items()
        )
        chips += "</p>"
    return (
        f'<header class="top"><p class="kind">Earful run report</p><h1>{_e(title)}</h1>'
        f'<div class="result r-{outcome}">{_badge(outcome, word)}<p>{_e(sentence)}</p></div>'
        f'{chips}<dl class="facts">{rows}</dl>'
        '<p class="scope"><b>What this is evidence of.</b> One run of the framework on a '
        "virtual clock, against scripted providers for the user, the model and the voice, "
        "a simulated audio sink and a fake backend. Playout means audio the sink consumed. "
        "Nothing here measures a network, a client buffer or what a caller heard.</p>"
        "</header>"
    )


def _invalid(report: Report | None, error: str) -> str:
    if report is None:
        return (
            f'<section class="invalid" id="invalid"><h2>{_badge("unchecked", "Not checked")}'
            f"</h2><p>The header declares a contract policy the checker refuses, so no "
            f"contract was checked. The timeline below shows what the ledger holds.</p>"
            f"<ul><li>{_e(error)}</li></ul></section>"
        )
    if report.valid:
        return ""
    reasons = "".join(f"<li>{_e(reason)}</li>" for reason in report.invalid)
    return (
        f'<section class="invalid" id="invalid"><h2>{_badge("invalid", "Invalid run")} '
        f"{_plural(len(report.invalid), 'reason')}</h2>"
        "<p>An invalid run yields no verdict for any contract. It did not pass and it did "
        "not fail. The timeline below shows what the ledger holds.</p>"
        f"<ul>{reasons}</ul></section>"
    )


def _frozen_expectation(manifest: dict[str, Any]) -> Expectation | None:
    predicate = _dict(manifest, "predicate")
    if predicate.get("contract") == "expect" and isinstance(predicate.get("expectation"), dict):
        with contextlib.suppress(ValueError, TypeError, KeyError):
            return Expectation.from_json(predicate["expectation"])
    return None


def _bundle(manifest: dict[str, Any], digest: str) -> str:
    predicate = _dict(manifest, "predicate")
    rule = f"{_str(predicate, 'contract', '?')}/{_str(predicate, 'rule', '?')}"
    label = _label_suffix(rule)
    framework = _dict(manifest, "framework")
    which = "neither recorded ledger"
    for name, words in (("minimal", "the reduced case"), ("original", "the case as found")):
        if _str(_dict(manifest, name), "hash") == digest:
            which = f"{words} ({name})"
    known = which != "neither recorded ledger"
    out = [
        '<section class="bundle" id="bundle"><h2>From a failure bundle</h2>',
        (
            f"<p>The bundle froze <b>{_e(rule)}</b>{label} on "
            f"{_e(_str(framework, 'name', '?'))} {_e(_str(framework, 'version'))}, "
            f"{_e(_str(manifest, 'clock', '?'))} clock. "
        ),
        (
            f"This ledger is {_e(which)}: its hash matches the manifest.</p>"
            if known
            else "This ledger's hash matches neither ledger the manifest records.</p>"
        ),
        (
            '<table class="plain"><thead><tr><th></th><th>speeches</th><th>delays</th>'
            "<th>faults</th><th>what the checker found for the frozen rule</th></tr></thead>"
            "<tbody>"
        ),
    ]
    for name, words in (("original", "as found"), ("minimal", "reduced")):
        if predicate.get("contract") == "METAMORPHIC":
            words = "baseline (as found)" if name == "original" else "variant (reduced)"
        part = _dict(manifest, name)
        findings = "<br>".join(_e(f) for f in _list(part, "findings")) or "none recorded"
        out.append(
            f"<tr><th>{words}</th><td>{_e(part.get('speeches', '?'))}</td>"
            f"<td>{_e(part.get('delays', '?'))}</td><td>{_e(part.get('faults', '?'))}</td>"
            f"<td>{findings}</td></tr>"
        )
    out.append("</tbody></table>")
    if exp := _frozen_expectation(manifest):
        out.append(f"<p>Formula: <code>{_e(exp.formula.describe())}</code></p>")
    reduction = _dict(manifest, "reduction")
    if reduction:
        complete = (
            "The reduction finished."
            if reduction.get("complete") is True
            else "The reduction stopped when its run budget was spent."
        )
        steps = "".join(f"<li>{_e(step)}</li>" for step in _list(reduction, "steps"))
        differences = _list(reduction, "differences")
        differs = (
            "".join(
                f"<li>{_e(_one_line(d if isinstance(d, str) else _json(d)))}</li>"
                for d in differences
            )
            or "<li>none: the author's scenario fails as written, or none was given</li>"
        )
        out.append(
            f"<p><b>Reduction.</b> {_e(reduction.get('runs', '?'))} runs. {complete}</p>"
            f"<ul>{steps}</ul><p>Differences from the author's scenario:</p><ul>{differs}</ul>"
        )
    min_targets = _list(_dict(manifest, "minimal"), "fault_targets")
    orig_targets = _list(_dict(manifest, "original"), "fault_targets")
    targets = min_targets or orig_targets
    if targets:
        changed_note = (
            " (fault targets changed during reduction)"
            if reduction.get("fault_targets_changed") is True
            else ""
        )
        target_items = "".join(f"<li>{_e(t)}</li>" for t in targets)
        out.append(f"<p><b>Fault targets{changed_note}.</b></p><ul>{target_items}</ul>")
    windows = _list(manifest, "windows")
    if windows:
        out.append(
            "<p><b>Windows.</b> How far each time of the reduced case can move while the "
            "rule still breaks.</p>"
            '<table class="plain"><thead><tr><th>variable</th><th>from</th><th>to</th>'
            "<th>width</th><th>below</th><th>above</th><th>located to</th><th></th></tr>"
            "</thead><tbody>"
        )
        for w in windows:
            cells = [
                _e(_str(w, "variable", "?")),
                *(
                    _e(_sec(value)) if value is not None else "?"
                    for value in (_int(w, "lo_us"), _int(w, "hi_us"), _int(w, "width_us"))
                ),
                _e(_str(w, "lo_end", "?")),
                _e(_str(w, "hi_end", "?")),
                _e(_sec(_int(w, "resolution_us") or 0)),
                "an instant: it says nothing about the system"
                if isinstance(w, dict) and w.get("instant") is True
                else "",
            ]
            out.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
        out.append("</tbody></table>")
    replay = _dict(manifest, "replay")
    environment = _dict(manifest, "environment")
    made = ", ".join(f"{_e(k)} {_e(_clip(v, 20))}" for k, v in sorted(environment.items()))
    if replay or made:
        out.append(
            f'<p class="small">Run {_e(replay.get("repeats", "?"))} times when the bundle '
            f"was made, giving {_e(replay.get('distinct_hashes', '?'))} distinct ledger. "
            f"Made with: {made or 'not stated'}.</p>"
        )
    out.append("</section>")
    return "".join(out)


def _seq_links(run: _Run, indexes: list[int]) -> str:
    return " ".join(
        f'<a class="seq" href="#t{i}" title="{_e(run.evs[i].kind)}">{_e(run.evs[i].seq)}</a>'
        for i in indexes
    )


def _selection_bars(run: _Run, selections: _Selections, timeline: _Timeline) -> str:
    out = []
    clear = '<a class="clear" href="#timeline">clear</a>'
    for group in selections.groups:
        times = [run.evs[i].t for i in group.events]
        known = [t for t in times if t is not None]
        when = ""
        if known and min(known) == max(known):
            when = f", at {_e(timeline.at(known[0]))}"
        elif known:
            when = f", {_e(timeline.at(min(known)))} to {_e(timeline.at(max(known)))}"
        out.append(
            f'<div class="sel" id="{group.anchor}" data-k="{group.anchor}"><p>{group.title}</p>'
            f'<p class="small">Rests on {_plural(len(group.events), "event")}{when}: '
            f"{_seq_links(run, group.events)} "
            f'<a href="#{group.detail}">verdict</a> {clear}</p></div>'
        )
    for ev in run.evs:
        used = "".join(
            f' <a href="#{g.anchor}">{g.short}</a>' for g in selections.member.get(ev.i, [])
        )
        raw_data = ev.raw.get("data") if isinstance(ev.raw, dict) else ev.raw
        out.append(
            f'<div class="sel" id="t{ev.i}" data-k="s{ev.i}"><p><b>{_e(ev.kind)}</b>, '
            f"seq {_e(ev.seq)}, {_e(ev.source)}, at {_e(timeline.at(ev.t))} "
            f'<code>{_e(_clip(_json(raw_data), 260))}</code></p><p class="small">'
            f'<a href="#e{ev.i}">row in the event table</a>'
            f"{' Used by:' + used if used else ' No verdict rests on it.'} {clear}</p></div>"
        )
    out.append(
        '<div class="sel sel-none"><p>Nothing is highlighted.</p><p class="small">Select a '
        "verdict, a finding or a mark to highlight the events it rests on, on the timeline "
        "and in the event table.</p></div>"
    )
    return "".join(out)


def _selection_css(run: _Run, selections: _Selections) -> str:
    targets = [f"#{g.anchor}:target~section .{g.anchor}" for g in selections.groups]
    targets += [f"#t{ev.i}:target~section .s{ev.i}" for ev in run.evs]
    if not targets:
        return ""
    return (
        ",".join(targets)
        + "{fill:var(--hl-bg);stroke:var(--hl);background:var(--hl-bg);visibility:visible}"
    )


def _label_suffix(predicate: str) -> str:
    label = label_of(predicate)
    return f" ({_e(label)})" if label else ""


def _verdict(run: _Run, v: Verdict, selections: _Selections) -> str:
    group = selections.of_verdict[id(v)]
    number = selections.number[id(v)]
    findings = ""
    for f in v.findings:
        found: _Group | None = selections.of_finding.get(id(f))
        link = (
            f' <a class="show" href="#{found.anchor}">highlight '
            f"{_plural(len(found.events), 'event')}</a> {_seq_links(run, found.events)}"
            if found is not None
            else ""
        )
        label = _label_suffix(f"{v.contract}/{f.code or f.rule}")
        code = f" <code>{_e(f.code)}</code>" if f.code else ""
        findings += f"<li><b>{_e(f.rule)}</b>{code}{label}: {_e(f.detail)}{link}</li>"
    flags = "".join(
        f'<li><code class="flag">{_e(flag)}</code> '
        f"{_e(FLAGS.get(flag, 'A qualification the checker attached to this verdict.'))}</li>"
        for flag in v.flags
    )
    measures = (
        f"<details><summary>measures</summary><pre>{_e(_json(v.measures, indent=1))}</pre>"
        "</details>"
        if v.measures
        else ""
    )
    evidence = (
        f'<p class="small"><a class="show" href="#{group.anchor}">Highlight the '
        f"{_plural(len(group.events), 'event')} this verdict rests on</a> "
        f"{_seq_links(run, group.events)}"
        f"{' Witnesses: ' + _e(', '.join(v.witnesses)) + '.' if v.witnesses else ''}</p>"
        if group.events
        else '<p class="small">This verdict names no event.</p>'
    )
    return (
        f'<div class="verdict o-{_e(v.outcome)} {group.anchor}" id="d{number}">'
        f"<p>{_badge(v.outcome)} <b>{_e(_instance(v.instance))}</b>: {_e(v.summary)}</p>"
        f"{'<ul class=findings>' + findings + '</ul>' if findings else ''}"
        f"{'<ul class=flags>' + flags + '</ul>' if flags else ''}"
        f"{evidence}{measures}</div>"
    )


def _verdicts(run: _Run, report: Report | None, selections: _Selections) -> str:
    if report is None or not report.valid:
        return (
            '<section id="verdicts"><h2>Verdicts</h2><p class="none">There are no verdicts. '
            "An invalid or unchecked run has no result for any contract.</p></section>"
        )
    out = ['<section id="verdicts"><h2>Verdicts</h2>']
    for name, result in report.results.items():
        title, statement = CONTRACT_TITLES.get(name, ("", ""))
        out.append(
            f'<div class="contract" id="c-{_e(name)}"><h3><span class="cid">{_e(name)}</span> '
            f"{_e(title)} {_badge(result.outcome)}</h3>"
            f'<p class="statement">{_e(statement)}</p>'
        )
        if result.outcome == NOT_EXERCISED:
            out.append(
                '<p class="none">Not exercised: this run has no instance of the contract. '
                "That is not a pass.</p>"
            )
        shown = [v for v in result.verdicts if v.outcome != PASS or v.flags]
        plain = [v for v in result.verdicts if v.outcome == PASS and not v.flags]
        out += [_verdict(run, v, selections) for v in shown]
        if plain:
            passes = "1 plain pass" if len(plain) == 1 else f"{len(plain)} plain passes"
            out.append(f'<details class="plain-pass"><summary>{passes}</summary>')
            out += [_verdict(run, v, selections) for v in plain]
            out.append("</details>")
        out += [f'<p class="note"><b>Note.</b> {_e(note)}</p>' for note in result.notes]
        policy = {k: v for k, v in result.policy.items() if v not in ((), [], None)}
        if policy:
            out.append(
                f'<p class="small policy">Policy: <code>{_e(_one_line(_json(policy)))}</code></p>'
            )
        out.append("</div>")
    out.append("</section>")
    return "".join(out)


_MAX_PRE_CHARS = 32_768


def _table(run: _Run, selections: _Selections, timeline: _Timeline) -> str:
    rows = []
    for ev in run.evs:
        data = _json(ev.raw.get("data")) if isinstance(ev.raw, dict) else _json(ev.raw)
        if len(data) > _MAX_PRE_CHARS:
            body = f"{data[:_MAX_PRE_CHARS]}\n... [truncated; {len(data)} chars total]"
            shown = (
                f"<details><summary><code>{_e(_clip(data, 140))}</code></summary>"
                f"<pre>{_e(body)}</pre></details>"
            )
        elif _cells(data) > 150:
            shown = (
                f"<details><summary><code>{_e(_clip(data, 140))}</code></summary>"
                f"<pre>{_e(data)}</pre></details>"
            )
        else:
            shown = f"<code>{_e(data)}</code>"
        raw_t = f"t_us {ev.t}" if ev.t is not None else "no t_us"
        source = ev.source if ev.source in _SOURCES else "other"
        rows.append(
            f'<tr id="e{ev.i}" class="{selections.classes(ev.i)}" data-src="{_e(ev.source)}">'
            f'<td class="num"><a href="#t{ev.i}" title="highlight on the timeline">{_e(ev.seq)}'
            f'</a></td><td class="num" title="{_e(raw_t)}">{_e(timeline.at(ev.t))}</td>'
            f'<td class="nw"><span class="src src-{source}"></span>{_e(ev.source)}</td>'
            f'<td class="nw"><code>{_e(ev.kind)}</code></td><td>{shown}</td></tr>'
        )
    return (
        '<section id="events"><h2>Events</h2>'
        f'<p class="small">Every line of the ledger, in order. '
        f"Time is in seconds from the origin. "
        f"A seq links to its mark on the timeline.</p>"
        '<div class="ev-tools"></div>'
        '<div class="ev-scroll"><table class="events"><thead><tr><th>seq</th><th>time</th>'
        "<th>source</th><th>kind</th><th>data</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div></section>"
    )


_SOURCES = ("world", "llm", "sink", "backend", "framework", "harness", "application")


def _legend() -> str:
    items = "".join(f"<li>{mark}<span>{_e(text)}</span></li>" for mark, text in _legend_marks())
    return (
        f'<ul class="legend">{items}</ul>'
        '<p class="small">An arrow points at the instant something starts. A pole stands at '
        "the instant of a single event. Framework marks that share an instant are drawn "
        "side by side, in ledger order. Every mark is a link.</p>"
    )
