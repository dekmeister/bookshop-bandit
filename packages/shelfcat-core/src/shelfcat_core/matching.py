"""Candidate scoring for the title/author path (photos, free text)."""

from __future__ import annotations

import difflib
from typing import Any

from .normalise import fold, normalise_title, surname, work_match_key
from .providers import merge_candidates
from .providers.base import Candidate


def _sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    seq = difflib.SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    tok = len(ta & tb) / max(len(ta | tb), 1)
    contain = 0.9 if (a in b or b in a) and min(len(a), len(b)) >= 4 else 0.0
    return max(seq, tok, contain)


def title_similarity(read: str, cand: Candidate) -> float:
    r = normalise_title(read)
    full = normalise_title(f"{cand.title} {cand.subtitle or ''}")
    main = normalise_title(cand.title.split(":")[0])
    return max(_sim(r, main), _sim(r, full))


def score(
    cand: Candidate, title: str, authors: list[str] | None = None, series: str | None = None
) -> float:
    t = title_similarity(title, cand)
    if authors:
        read = {surname(a) for a in authors if a}
        cand_names = {surname(a.name) for a in cand.authors}
        a = 1.0 if read & cand_names else 0.0
        s = 0.7 * t + 0.3 * a
    else:
        s = 0.85 * t  # no author read: never as confident as a full match
    if series and cand.series and fold(series) in fold(cand.series):
        s = min(1.0, s + 0.05)
    return round(s, 4)


def group_by_work(cands: list[Candidate]) -> list[Candidate]:
    """Collapse candidates for the same work from several providers (priority kept)."""
    groups: dict[str, list[Candidate]] = {}
    order: list[str] = []
    for c in cands:
        key = c.ol_work_key or work_match_key(c.title, c.authors[0].name if c.authors else None)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(c)
    return [merge_candidates(groups[k]) for k in order]


def rank(
    cands: list[Candidate],
    title: str,
    authors: list[str] | None,
    series: str | None,
    top_n: int = 5,
) -> list[Candidate]:
    grouped = group_by_work(cands)
    for c in grouped:
        c.score = score(c, title, authors, series)
    grouped.sort(key=lambda c: -(c.score or 0))
    return grouped[:top_n]


def is_single_match(ranked: list[Candidate], threshold: float, margin: float) -> bool:
    if not ranked or (ranked[0].score or 0) < threshold:
        return False
    return len(ranked) == 1 or (ranked[0].score or 0) - (ranked[1].score or 0) >= margin


def candidate_summary(c: Candidate) -> dict[str, Any]:
    return {
        "title": c.title,
        "subtitle": c.subtitle,
        "authors": [a.name for a in c.authors],
        "year": c.year,
        "format": c.format,
        "isbn13": c.isbn13,
        "series": c.series,
        "series_index": c.series_index,
        "score": c.score,
    }
