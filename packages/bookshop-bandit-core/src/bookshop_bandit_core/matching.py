"""Candidate scoring for the title/author path (photos, free text)."""

from __future__ import annotations

import difflib
from typing import Any

from .isbn import work_isbns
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


def work_keys_of(title: str, first_author: str | None, ol_work_key: str | None) -> set[str]:
    """Keys under which two candidates count as one work: the Open Library work key, and the
    main title with the first author's surname. Open Library often has several work records
    for one book; told apart only by key, they tie on score and look like a choice."""
    keys = {f"title:{work_match_key(title, None)}|{surname(first_author) if first_author else ''}"}
    if ol_work_key:
        keys.add(f"ol:{ol_work_key}")
    return keys


def work_keys(c: Candidate) -> set[str]:
    return work_keys_of(c.title, c.authors[0].name if c.authors else None, c.ol_work_key)


def group_by_work(cands: list[Candidate]) -> list[Candidate]:
    """Collapse candidates for the same work, from one provider or several (priority kept)."""
    groups: list[tuple[set[str], list[Candidate]]] = []
    for c in cands:
        keys = work_keys(c)
        group = next((g for g in groups if g[0] & keys), None)
        if group is None:
            groups.append((keys, [c]))
        else:
            group[0].update(keys)
            group[1].append(c)
    return [merge_candidates(members) for _keys, members in groups]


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


def _cand_titles(title: str, subtitle: str | None) -> set[str]:
    return {
        normalise_title(title),
        normalise_title(title.split(":")[0]),
        normalise_title(f"{title} {subtitle or ''}"),
    }


def exact_read(
    title: str | None,
    authors: list[str] | None,
    cand_title: str,
    subtitle: str | None,
    cand_authors: list[str],
) -> bool:
    """The reading's title equals the candidate's (main title, or title plus subtitle) and an
    author's surname read from the spine is one of the candidate's."""
    if not title or not authors:
        return False
    return normalise_title(title) in _cand_titles(cand_title, subtitle) and bool(
        {surname(a) for a in authors if a} & {surname(a) for a in cand_authors if a}
    )


def reading_decides(ranked: list[Candidate], title: str | None, authors: list[str] | None) -> bool:
    """The top candidate is an exact title-and-author match and no other is.

    Candidates are already grouped by work, so the others are different works whose titles
    the spine does not show (a collection containing it, a study guide, an adaptation, a
    translation, a record with junk in its title). The reading rules them out. Two different
    works that both match exactly (only possible with different Open Library keys and a
    shared co-author) leave it undecided.
    """
    if not ranked:
        return False

    def ok(c: Candidate) -> bool:
        return exact_read(title, authors, c.title, c.subtitle, [a.name for a in c.authors])

    return ok(ranked[0]) and not any(ok(c) for c in ranked[1:])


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
        "provider": c.provider,
        "work_isbns": work_isbns(c.provider_ids),
    }
