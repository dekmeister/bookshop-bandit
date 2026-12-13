"""Open Library provider. No API key; clients identify themselves in the User-Agent.

https://openlibrary.org/developers/api allows 1 request a second, or 3 for clients
that send an application name and a contact address.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..isbn import isbn13_to_10, normalise_isbn
from ..normalise import surname
from .base import AuthorRef, Candidate
from .http import CachedHttp, user_agent

BASE = "https://openlibrary.org"

log = logging.getLogger(__name__)
SEARCH_FIELDS = (
    "key,title,subtitle,author_name,author_key,first_publish_year,"
    "publisher,isbn,language,cover_i,series_name,series_key"
)


def _year(text: str | None) -> int | None:
    m = re.search(r"\b(1[5-9]\d\d|20\d\d)\b", text or "")
    return int(m.group(1)) if m else None


def _key(path: str | None, prefix: str = "") -> str | None:
    """'/works/OL45804W' -> 'OL45804W'."""
    if not path:
        return None
    return path.rsplit("/", 1)[-1]


class OpenLibrary:
    """BookProvider and BatchSearch. Config: ``contact`` in ``[providers.<name>]``,
    falling back to ``providers.contact``."""

    def __init__(self, app, name: str = "openlibrary", cfg: dict[str, Any] | None = None):
        self.name = name
        contact = (cfg or {}).get("contact") or app.config.get("providers.contact")
        if not contact:
            log.warning(
                "no contact address (providers.contact in config.toml); "
                "Open Library limits anonymous clients to 1 request a second"
            )
        self.http = CachedHttp(
            app, name, agent=user_agent(contact), min_interval=0.35 if contact else 1.0
        )

    def lookup_isbn(self, isbn13: str) -> Candidate | None:
        edition = self.http.get_json(f"{BASE}/isbn/{isbn13}.json")
        found = self.http.get_json(
            f"{BASE}/search.json", {"isbn": isbn13, "fields": SEARCH_FIELDS, "limit": 1}
        )
        doc = (found or {}).get("docs", [None])[0] if (found or {}).get("docs") else None
        if not edition and not doc:
            return None
        cand = (
            self._from_doc(doc)
            if doc
            else Candidate(provider=self.name, title=edition.get("title", ""))
        )
        if edition:
            self._apply_edition(cand, edition)
        cand.isbn13 = isbn13
        cand.isbn10 = cand.isbn10 or isbn13_to_10(isbn13)
        return cand

    def search(self, title: str, author: str | None = None) -> list[Candidate]:
        found = self.http.get_json(
            f"{BASE}/search.json",
            {"title": title, "author": author, "fields": SEARCH_FIELDS, "limit": 10},
        )
        return [self._from_doc(d) for d in (found or {}).get("docs", []) if d.get("title")]

    def search_batch(self, queries: list[tuple[str, str]]) -> list[Candidate]:
        """One request for many (title, author) pairs. The results come back pooled."""
        clauses = []
        for title, author in queries:
            # Bare lower-case words, so nothing in a spine read acts as query syntax
            words, names = (re.findall(r"\w+", x.lower()) for x in (title, surname(author)))
            if words and names:
                clauses.append(f"(title:({' '.join(words)}) AND author:({' '.join(names)}))")
        if not clauses:
            return []
        found = self.http.get_json(
            f"{BASE}/search.json",
            {"q": " OR ".join(clauses), "fields": SEARCH_FIELDS, "limit": 10 * len(clauses)},
        )
        return [self._from_doc(d) for d in (found or {}).get("docs", []) if d.get("title")]

    # -- mapping -------------------------------------------------------------------
    def _from_doc(self, doc: dict[str, Any]) -> Candidate:
        names = doc.get("author_name") or []
        keys = doc.get("author_key") or []
        authors = [
            AuthorRef(name=n, ol_author_key=keys[i] if i < len(keys) else None)
            for i, n in enumerate(names)
        ]
        series = (doc.get("series_name") or [None])[0]
        langs = doc.get("language") or []
        c = Candidate(
            provider=self.name,
            title=doc.get("title", ""),
            subtitle=doc.get("subtitle"),
            authors=authors,
            publishers=(doc.get("publisher") or [])[:1],
            first_published_year=doc.get("first_publish_year"),
            ol_work_key=_key(doc.get("key"), "/works/"),
            language=langs[0] if len(langs) == 1 else None,
            series=series,
            cover_url=(
                f"https://covers.openlibrary.org/b/id/{doc['cover_i']}-L.jpg"
                if doc.get("cover_i")
                else None
            ),
        )
        isbns = [i for i in (normalise_isbn(x) for x in doc.get("isbn") or []) if i]
        if isbns:
            c.provider_ids["ol_search_isbns"] = ",".join(sorted(set(isbns))[:5])
        return c

    def _apply_edition(self, c: Candidate, ed: dict[str, Any]) -> None:
        c.title = c.title or ed.get("title", "")
        c.subtitle = c.subtitle or ed.get("subtitle")
        if ed.get("publishers"):
            c.publishers = list(ed["publishers"])
        c.year = _year(ed.get("publish_date"))
        c.pages = ed.get("number_of_pages")
        c.format = ed.get("physical_format")
        if ed.get("covers"):
            cid = next((x for x in ed["covers"] if isinstance(x, int) and x > 0), None)
            if cid:
                c.cover_url = f"https://covers.openlibrary.org/b/id/{cid}-L.jpg"
        if ed.get("key"):
            c.provider_ids["ol_edition_key"] = _key(ed["key"], "/books/")
        if not c.ol_work_key and ed.get("works"):
            c.ol_work_key = _key(ed["works"][0].get("key"), "/works/")
        langs = [_key(lang.get("key"), "/languages/") for lang in ed.get("languages") or []]
        if len(langs) == 1:
            c.language = langs[0]
        if ed.get("isbn_10"):
            c.isbn10 = ed["isbn_10"][0]
        if ed.get("series") and not c.series:
            c.series = ed["series"][0]
