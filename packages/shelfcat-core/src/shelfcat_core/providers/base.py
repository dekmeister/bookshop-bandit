"""The BookProvider port and the Candidate shape every provider returns."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field


class AuthorRef(BaseModel):
    name: str
    ol_author_key: str | None = None
    wikidata_qid: str | None = None
    role: str = "author"


class Candidate(BaseModel):
    provider: str
    title: str
    subtitle: str | None = None
    authors: list[AuthorRef] = Field(default_factory=list)
    publishers: list[str] = Field(default_factory=list)
    year: int | None = None
    first_published_year: int | None = None
    isbn13: str | None = None
    isbn10: str | None = None
    pages: int | None = None
    format: str | None = None
    language: str | None = None
    cover_url: str | None = None
    ol_work_key: str | None = None
    series: str | None = None
    series_index: str | None = None
    provider_ids: dict[str, str] = Field(default_factory=dict)
    provenance: dict[str, str] = Field(default_factory=dict)
    score: float | None = None


@runtime_checkable
class BookProvider(Protocol):
    name: str

    def lookup_isbn(self, isbn13: str) -> Candidate | None: ...

    def search(self, title: str, author: str | None = None) -> list[Candidate]: ...
