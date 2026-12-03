"""A ledger as one HTML page: a timeline of the run, the verdicts and every event."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..checker import PolicyError, Report, check
from ..ledger import ledger_hash
from ..temporal import Expectation
from .assembly import _Timeline
from .assets import _CSS, _JS
from .model import MAX_WIDTH as MAX_WIDTH
from .model import OUTCOME_WORDS as OUTCOME_WORDS
from .model import Event, _dict, _e, _Run, _Selections, _str
from .primitives import _badge as _badge
from .primitives import _status_shape as _status_shape
from .sections import (
    _bundle,
    _frozen_expectation,
    _header,
    _invalid,
    _legend,
    _overall,
    _selection_bars,
    _selection_css,
    _table,
    _verdicts,
)


def _page(
    events: list[Event],
    report: Report | None,
    *,
    title: str | None = None,
    manifest: dict[str, Any] | None = None,
    error: str = "",
) -> str:
    """``report`` is None when the checker refused the header's policy; ``error`` says why."""
    run = _Run(events)
    digest = ledger_hash(events)
    selections = _Selections(run, report)
    is_minimal = manifest is not None and _str(_dict(manifest, "minimal"), "hash") == digest
    timeline = _Timeline(run, report, selections, manifest, is_minimal)
    drawn = timeline.build()
    name = title if title is not None else (_str(run.header, "case") or "Ledger")
    _outcome, word, _sentence = _overall(report, error)
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{_e(name)}: {_e(word.lower())} | Earful</title>",
        f"<style>{_CSS}{_selection_css(run, selections)}</style>",
        "</head><body><main>",
        _header(run, report, error, name, digest),
        _invalid(report, error),
        (
            "<section><h2>Unheard speech</h2><ul>"
            + "".join(f"<li>{_e(line)}</li>" for line in report.unheard)
            + "</ul></section>"
        )
        if report and report.unheard
        else "",
        _bundle(manifest, digest) if manifest is not None else "",
        _selection_bars(run, selections, timeline),
        (
            '<section id="timeline"><h2>Timeline</h2>'
            f'<p class="small">Seconds from the user origin, {timeline.scale:.3g} px per second. '
            "The timeline scrolls sideways.</p>"
        ),
        drawn,
        _legend(),
        "</section>",
        _verdicts(run, report, selections),
        _table(run, selections, timeline),
        (
            '<footer><p class="small">Rendered from the ledger alone by earful.core.html. '
            "The same ledger gives the same page.</p></footer>"
        ),
        f"</main><script>{_JS}</script></body></html>",
    ]
    return "\n".join(part for part in parts if part) + "\n"


def render(
    events: list[dict[str, Any]],
    *,
    title: str | None = None,
    manifest: dict[str, Any] | None = None,
    expect: Sequence[Expectation] = (),
) -> str:
    """One complete HTML document for the ledger ``events``, valid or not."""
    report: Report | None
    error = ""
    if not expect and manifest and (frozen := _frozen_expectation(manifest)):
        expect = (frozen,)
    try:
        report = check(events, expect=expect)
    except (PolicyError, ValueError) as exc:
        report, error = None, str(exc)
    return _page(events, report, title=title, manifest=manifest, error=error)


def render_bundle(directory: Path, which: str = "minimal") -> str:
    """The page for one ledger of a bundle; ``ValueError`` if the bundle or ledger is missing."""
    from .. import bundle

    if which not in bundle.FILES:
        raise ValueError(f"a bundle has no {which!r} ledger; choose from {sorted(bundle.FILES)}")
    loaded = bundle.load(directory)
    return render(
        loaded.ledger(which), title=f"{directory.name} ({which})", manifest=loaded.manifest
    )


__all__ = ["render", "render_bundle"]
