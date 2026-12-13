"""Google Books provider. Works without an API key, but the anonymous quota is very low."""

from __future__ import annotations

import logging
import re
from typing import Any

from ..isbn import normalise_isbn
from .base import AuthorRef, Candidate
from .http import CachedHttp, user_agent

BASE = "https://www.googleapis.com/books/v1/volumes"

log = logging.getLogger(__name__)


class GoogleBooks:
    """BookProvider. Secret: ``[<name>] api_key`` in secrets.toml (optional)."""

    def __init__(self, app, name: str = "googlebooks", cfg: dict[str, Any] | None = None):
        self.name = name
        # Google only compresses responses for a User-Agent that mentions gzip
        self.http = CachedHttp(app, name, agent=user_agent("gzip"))
        self.key = app.config.secret(f"{name}.api_key")
        if not self.key:
            log.warning(
                f"no Google Books API key ({name}.api_key in secrets.toml); "
                "anonymous requests are usually rate limited"
            )

    def _query(self, q: str, limit: int) -> list[dict[str, Any]]:
        data = self.http.get_json(
            BASE, {"q": q, "maxResults": limit, "key": self.key}, redact={"key"}
        )
        return (data or {}).get("items") or []

    def lookup_isbn(self, isbn13: str) -> Candidate | None:
        items = self._query(f"isbn:{isbn13}", 1)
        return self._map(items[0], isbn13) if items else None

    def search(self, title: str, author: str | None = None) -> list[Candidate]:
        q = f'intitle:"{title}"' + (f' inauthor:"{author}"' if author else "")
        return [self._map(i) for i in self._query(q, 10)]

    def _map(self, item: dict[str, Any], isbn13: str | None = None) -> Candidate:
        v = item.get("volumeInfo", {})
        ids = {x.get("type"): x.get("identifier") for x in v.get("industryIdentifiers") or []}
        m = re.match(r"(\d{4})", v.get("publishedDate") or "")
        thumb = (v.get("imageLinks") or {}).get("thumbnail")
        return Candidate(
            provider=self.name,
            title=v.get("title", ""),
            subtitle=v.get("subtitle"),
            authors=[AuthorRef(name=a) for a in v.get("authors") or []],
            publishers=[v["publisher"]] if v.get("publisher") else [],
            year=int(m.group(1)) if m else None,
            isbn13=isbn13 or normalise_isbn(ids.get("ISBN_13") or ""),
            isbn10=ids.get("ISBN_10"),
            pages=v.get("pageCount"),
            language=v.get("language"),
            cover_url=thumb.replace("http://", "https://") if thumb else None,
            provider_ids={"google_volume_id": item["id"]} if item.get("id") else {},
        )
