"""Book data providers: tried in priority order, merged field by field with provenance."""

from __future__ import annotations

from ..errors import ProviderError
from ..plugins import load
from .base import AuthorRef, BookProvider, Candidate

__all__ = [
    "AuthorRef",
    "BookProvider",
    "Candidate",
    "build_providers",
    "lookup_isbn",
    "search",
    "merge_candidates",
]

MERGE_FIELDS = (
    "title",
    "subtitle",
    "authors",
    "publishers",
    "year",
    "first_published_year",
    "isbn10",
    "pages",
    "format",
    "language",
    "cover_url",
    "ol_work_key",
    "series",
    "series_index",
)


def build_providers(app) -> list[BookProvider]:
    out = []
    for name in app.config.get("providers.order", []):
        cls = load("shelfcat.providers", name)
        out.append(cls(app))
    return out


def merge_candidates(cands: list[Candidate]) -> Candidate | None:
    """First non-empty value per field wins, in provider priority order."""
    cands = [c for c in cands if c]
    if not cands:
        return None
    merged = cands[0].model_copy(deep=True)
    merged.provenance = {}
    for f in MERGE_FIELDS:
        for c in cands:
            val = getattr(c, f)
            if val not in (None, "", []):
                setattr(merged, f, val)
                merged.provenance[f] = c.provider
                break
    # Author keys: fill Open Library keys from any provider whose names line up
    for c in cands[1:]:
        merged.provider_ids = {**c.provider_ids, **merged.provider_ids}
    merged.provider = "+".join(dict.fromkeys(c.provider for c in cands))
    return merged


def lookup_isbn(app, isbn13: str) -> Candidate | None:
    """Query every provider; raise ProviderError only if all failed on the network."""
    results, errors = [], []
    for p in app.providers:
        try:
            results.append(p.lookup_isbn(isbn13))
        except ProviderError as e:
            errors.append(str(e))
    if errors and len(errors) == len(app.providers):
        raise ProviderError("; ".join(errors))
    return merge_candidates([r for r in results if r])


def search(app, title: str, author: str | None = None) -> list[Candidate]:
    out, errors = [], []
    for p in app.providers:
        try:
            out.extend(p.search(title, author))
        except ProviderError as e:
            errors.append(str(e))
    if errors and len(errors) == len(app.providers):
        raise ProviderError("; ".join(errors))
    return out
