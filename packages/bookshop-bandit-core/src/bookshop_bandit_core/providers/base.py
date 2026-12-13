"""Book provider port (entry-point group ``bookshop_bandit.providers``) and the Candidate shape.

A provider answers two questions about books from one source: what edition an ISBN is,
and which books match a title and author. The core asks providers in ``providers.order``;
later ones are only fallbacks. See docs/providers.md for a guide to writing one.

**Construction.** The core builds each provider as ``cls(app, name, cfg)``:

- ``name`` is the provider's configured name, its entry in ``providers.order``;
- ``cfg`` is its own ``[providers.<name>]`` table from config.toml, or ``{}``. The key
  ``plugin`` picks the plugin (default: ``name``), so one plugin can run under two names.

Secrets (API keys) belong in secrets.toml under ``[<name>]``, read with
``app.config.secret(f"{name}.api_key")``.

**Errors.** Return ``None`` or ``[]`` when the source has no answer. Raise
``ProviderError`` when it could not answer (network, HTTP error, quota): the core then
asks the next provider, and an item no provider could answer is retried on a later run.
Raise nothing else for trouble at the source.

**HTTP.** ``providers.http.CachedHttp`` gives a provider the ``api_cache``, pacing,
retries and HTTP 429 cooldown the core expects; ``providers.http.user_agent`` builds the
User-Agent.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field

from ..errors import ProviderError

__all__ = ["AuthorRef", "BatchSearch", "BookProvider", "Candidate", "ProviderError"]


class AuthorRef(BaseModel):
    name: str
    ol_author_key: str | None = None  # 'OL1391085A', no '/authors/' prefix
    wikidata_qid: str | None = None  # 'Q123'
    role: str = "author"


class Candidate(BaseModel):
    """One book as a provider sees it. Leave unknown fields empty: never guess.

    ``provider`` is the provider's configured ``name``. ``isbn13`` is 13 digits without
    hyphens. ``ol_work_key`` is a bare key ('OL45804W'). Anything else the source
    identifies the book by goes in ``provider_ids``, as strings. ``provenance`` and
    ``score`` are filled by the core.
    """

    provider: str
    title: str
    subtitle: str | None = None
    authors: list[AuthorRef] = Field(default_factory=list)
    publishers: list[str] = Field(default_factory=list)
    year: int | None = None  # of this edition
    first_published_year: int | None = None  # of the work
    isbn13: str | None = None
    isbn10: str | None = None
    pages: int | None = None
    format: str | None = None
    language: str | None = None
    cover_url: str | None = None  # https
    ol_work_key: str | None = None
    series: str | None = None
    series_index: str | None = None
    provider_ids: dict[str, str] = Field(default_factory=dict)
    provenance: dict[str, str] = Field(default_factory=dict)
    score: float | None = None


@runtime_checkable
class BookProvider(Protocol):
    name: str  # the configured name; also keys its cache and pace

    def lookup_isbn(self, isbn13: str) -> Candidate | None:
        """The edition with this (normalised, checked) ISBN-13, or None if unknown."""
        ...

    def search(self, title: str, author: str | None = None) -> list[Candidate]:
        """Books matching a title and, if given, an author, best first (about 10 at most).

        ``title`` and ``author`` may be read off a spine, so treat them as plain words,
        never as query syntax. The core scores and ranks the results itself."""
        ...


@runtime_checkable
class BatchSearch(Protocol):
    """Optional: many title searches in one request. Used only on the first provider.

    ``queries`` holds (title, author) pairs, ``providers.batch_size`` at most. Return the
    results pooled; the core matches them back to each pair, and searches any pair the
    pool does not clearly answer with ``search``. A failed batch should raise
    ``ProviderError``: its pairs are then searched one by one.
    """

    def search_batch(self, queries: list[tuple[str, str]]) -> list[Candidate]: ...
