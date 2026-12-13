"""Book data providers: tried in priority order, later ones only as fallbacks."""

from __future__ import annotations

from collections.abc import Callable

from ..errors import ProviderError, UsageError
from ..plugins import load
from .base import AuthorRef, BatchSearch, BookProvider, Candidate

__all__ = [
    "AuthorRef",
    "BatchSearch",
    "BookProvider",
    "Candidate",
    "build_provider",
    "build_providers",
    "lookup_isbn",
    "search",
    "search_batch",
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


def build_provider(app, name: str) -> BookProvider:
    """The provider configured as ``name``: ``plugin(app, name, cfg)`` with its own
    ``[providers.<name>]`` table, or an instance injected as ``provider.<name>``."""
    injected = app.overridden(f"provider.{name}")
    if injected:
        return injected
    cfg = app.config.get(f"providers.{name}")
    if cfg is None:
        cfg = {}
    elif not isinstance(cfg, dict):
        raise UsageError(f"providers.{name} is a setting, so it cannot name a provider")
    plugin = cfg.get("plugin", name)
    provider = load("bookshop_bandit.providers", plugin)(app, name, dict(cfg))
    if not isinstance(provider, BookProvider):
        raise UsageError(
            f"provider plugin '{plugin}' does not implement BookProvider"
            " (name, lookup_isbn, search)"
        )
    return provider


def build_providers(app) -> list[BookProvider]:
    return [build_provider(app, name) for name in app.config.get("providers.order", [])]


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
    """Ask providers in priority order and take the first answer.

    Later providers are fallbacks. Raises ProviderError only if all of them failed.
    """
    errors = []
    for p in app.providers:
        try:
            found = p.lookup_isbn(isbn13)
        except ProviderError as e:
            errors.append(str(e))
            continue
        if found:
            return merge_candidates([found])
    if errors and len(errors) == len(app.providers):
        raise ProviderError("; ".join(errors))
    return None


def search(
    app,
    title: str,
    author: str | None = None,
    *,
    enough: Callable[[list[Candidate]], bool] = bool,
) -> list[Candidate]:
    """Search providers in priority order until ``enough`` accepts the results so far."""
    out, errors = [], []
    for p in app.providers:
        try:
            out.extend(p.search(title, author))
        except ProviderError as e:
            errors.append(str(e))
            continue
        if enough(out):
            break
    if errors and len(errors) == len(app.providers):
        raise ProviderError("; ".join(errors))
    return out


def search_batch(app, queries: list[tuple[str, str]]) -> list[Candidate]:
    """Pooled results for many title searches, from the first provider if it can batch.

    This is only a shortcut: a failed batch is dropped, and its reads are searched
    one by one like any other that the pool does not answer.
    """
    size = int(app.config.get("providers.batch_size", 20))
    first = app.providers[0] if app.providers else None
    if size < 2 or len(queries) < 2 or not isinstance(first, BatchSearch):
        return []
    out = []
    for start in range(0, len(queries), size):
        try:
            out.extend(first.search_batch(queries[start : start + size]))
        except ProviderError:
            continue
    return out
