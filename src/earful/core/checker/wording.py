"""Surface-form normalization and word-coordinate mapping for M1 and M2 replies.

An application or framework may strip TTS markup tags (such as ``<break time="500ms"/>`` or
``<speed ratio="1.2">...</speed>``) or run a TTS text filter (stripping markdown emphasis,
list bullets, or emoji) between ``llm.response.text`` and ``tts.synthesized``. These helpers
recognize every legitimate surface form of a reply and project remembered prefixes onto the
spoken word coordinates that carry audio stamps."""

from __future__ import annotations

import re

from ..context_policy import ContextPolicy
from ..unicode_alnum import is_alnum
from .records import Spoken, map_redacted_words, plain, redact_forms

# XML / SSML / LiveKit TTS markup tags (starts with a letter so '<12' math is untouched).
_TTS_MARKUP = re.compile(r"</?[A-Za-z][A-Za-z0-9:_-]*(?:\s+[^<>]*?)?/?>")
_NO_SPACE_BEFORE = frozenset(".,!?;:)]}\"'”’")


def _replace_tts_tag(match: re.Match[str]) -> str:
    text = match.string
    before = text[match.start() - 1] if match.start() > 0 else " "
    after = text[match.end()] if match.end() < len(text) else " "
    if before.isspace() or after.isspace() or after in _NO_SPACE_BEFORE:
        return ""
    return " "


def strip_tts_markup(text: str) -> str:
    """Remove XML/SSML/TTS markup tags while preserving surrounding words and math expressions."""
    cleaned = _TTS_MARKUP.sub(_replace_tts_tag, text)
    return " ".join(cleaned.split()) if cleaned != text else text


def has_spoken_stems(text: str) -> bool:
    """Whether ``strip_tts_markup(text)`` contains any alphanumeric word stems."""
    return any(is_alnum(ch) for ch in strip_tts_markup(text))


def _case_stem(token: str) -> str:
    return "".join(ch for ch in strip_tts_markup(token) if is_alnum(ch))


def _alnum_stem(token: str) -> str:
    return _case_stem(token).lower()


def _is_case_subsequence(part_words: list[str], raw_words: list[str]) -> bool:
    it = (_case_stem(r) for r in raw_words)
    for w in part_words:
        target = _case_stem(w)
        if target and target not in it:
            return False
    return True


def _unsynthesized_tail(part_words: list[str], raw_words: list[str]) -> list[str]:
    """Alphanumeric stems from ``raw_words`` remaining after matching ``part_words``."""
    r_idx = 0
    for w in part_words:
        target = _case_stem(w)
        if not target:
            continue
        while r_idx < len(raw_words) and _case_stem(raw_words[r_idx]) != target:
            r_idx += 1
        if r_idx < len(raw_words):
            r_idx += 1
    return [stem for r in raw_words[r_idx:] if (stem := _case_stem(r))]


def is_tts_transformed(item: Spoken) -> bool:
    """Whether ``item.parts`` reflects a TTS text filter/markup transform of ``item.text``
    (preserving case-sensitive alphanumeric word stems while removing markup/markdown/emoji)."""
    part_words = [w for p in item.parts for w in p.words]
    raw_p = plain(item.text)
    part_p = plain(" ".join(part_words))
    if not raw_p or not part_p or raw_p == part_p or part_p.startswith(raw_p + " "):
        return False
    raw_words = strip_tts_markup(item.text).split()
    if not _is_case_subsequence(part_words, raw_words):
        return False
    if raw_p.startswith(part_p):
        # Distinguish trailing non-alnum/markup stripping from truncated streaming TTS.
        part_stems = [_case_stem(w) for w in part_words if _case_stem(w)]
        raw_stems = [_case_stem(w) for w in raw_words if _case_stem(w)]
        return part_stems == raw_stems
    return True


def spoken_words_of(item: Spoken) -> list[str]:
    """The word list against which ``playout.played`` is counted for ``item``."""
    if is_tts_transformed(item):
        part_words = [w for p in item.parts for w in p.words]
        raw_words = strip_tts_markup(item.text).split()
        return part_words + _unsynthesized_tail(part_words, raw_words)
    return item.words


def project_word_span(
    raw_text: str, spoken_words: list[str], first_word: int, last_word: int
) -> tuple[int, int]:
    """Project an inclusive ``raw_text.split()`` word span onto ``spoken_words`` indices."""
    raw_tokens = list(re.finditer(r"\S+", raw_text))
    if len(raw_tokens) == len(spoken_words) and plain(" ".join(spoken_words)) == plain(raw_text):
        return first_word, last_word
    masked = _TTS_MARKUP.sub(lambda m: " " * len(m.group(0)), raw_text)
    s_idx = 0
    mapped: list[int] = []
    for raw_idx, match in enumerate(raw_tokens):
        sub_stems = [
            stem
            for tok in masked[match.start() : match.end()].split()
            if (stem := _alnum_stem(tok))
        ]
        token_indices: list[int] = []
        for stem in sub_stems:
            while s_idx < len(spoken_words) and not _alnum_stem(spoken_words[s_idx]):
                s_idx += 1
            if s_idx < len(spoken_words) and _alnum_stem(spoken_words[s_idx]) == stem:
                token_indices.append(s_idx)
                s_idx += 1
            elif s_idx + 1 < len(spoken_words) and _alnum_stem(spoken_words[s_idx + 1]) == stem:
                token_indices.append(s_idx + 1)
                s_idx += 2
        if first_word <= raw_idx <= last_word:
            mapped.extend(token_indices)
    if mapped:
        return mapped[0], mapped[-1]
    return first_word, last_word


def surface_forms(item: Spoken, policy: ContextPolicy) -> list[str]:
    """All valid surface forms of ``item``, ending with ``redact_forms(item.text, policy)``
    so existing diagnostic messages keep ``forms[-1]`` unchanged."""
    raw_forms = redact_forms(item.text, policy)
    extras: list[str] = []
    stripped = strip_tts_markup(item.text)
    if plain(stripped):
        extras.extend(redact_forms(stripped, policy))
    if is_tts_transformed(item):
        voiced = " ".join(w for p in item.parts for w in p.words)
        extras.extend(redact_forms(voiced, policy))
    seen = {plain(f) for f in raw_forms}
    unique_extras: list[str] = []
    for form in extras:
        key = plain(form)
        if key not in seen:
            seen.add(key)
            unique_extras.append(form)
    return [*unique_extras, *raw_forms]


def _align_raw_prefix_to_spoken(
    raw_words: list[str], raw_whole: int, raw_partly: int, spoken_words: list[str]
) -> tuple[int, int]:
    cleaned_prefix = strip_tts_markup(" ".join(raw_words[:raw_whole])).split()
    s_idx = 0
    for r_tok in cleaned_prefix:
        stem = _alnum_stem(r_tok)
        if not stem:
            continue
        while s_idx < len(spoken_words) and not _alnum_stem(spoken_words[s_idx]):
            s_idx += 1
        if s_idx < len(spoken_words) and _alnum_stem(spoken_words[s_idx]) == stem:
            s_idx += 1
        elif s_idx + 1 < len(spoken_words) and _alnum_stem(spoken_words[s_idx + 1]) == stem:
            s_idx += 2
    partly = 1 if (raw_partly and s_idx < len(spoken_words)) else 0
    return min(s_idx, len(spoken_words)), partly


def map_remembered_words(
    item: Spoken,
    spoken_words: list[str],
    text: str,
    policy: ContextPolicy,
    *,
    cut_short: bool,
) -> tuple[int, int, bool]:
    """Map remembered ``text`` onto ``spoken_words`` indices ``(whole, partly, obscured)``."""
    got = plain(text)
    spoken_text = " ".join(spoken_words)
    if any(plain(f).startswith(got) for f in redact_forms(spoken_text, policy)):
        return map_redacted_words(spoken_words, text, policy, cut_short=cut_short)
    stripped = strip_tts_markup(item.text)
    if any(plain(f).startswith(got) for f in redact_forms(stripped, policy)):
        stripped_words = stripped.split()
        rw, rp, obs = map_redacted_words(stripped_words, text, policy, cut_short=cut_short)
        w, p = _align_raw_prefix_to_spoken(stripped_words, rw, rp, spoken_words)
        return w, p, obs
    rw, rp, obs = map_redacted_words(item.words, text, policy, cut_short=cut_short)
    if spoken_words == item.words:
        return rw, rp, obs
    w, p = _align_raw_prefix_to_spoken(item.words, rw, rp, spoken_words)
    return w, p, obs


__all__ = [
    "has_spoken_stems",
    "is_tts_transformed",
    "map_remembered_words",
    "project_word_span",
    "spoken_words_of",
    "strip_tts_markup",
    "surface_forms",
]
