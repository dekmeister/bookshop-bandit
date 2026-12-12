"""Shared HTTP plumbing for providers: api_cache, rate limiting, retry with backoff."""

from __future__ import annotations

import json
import time
from datetime import timedelta
from typing import Any

import httpx

from .. import __version__, timeutil
from ..errors import ProviderError

_last_call: dict[str, float] = {}


def user_agent(contact: str | None) -> str:
    ua = f"shelfcat/{__version__} (personal book catalogue; +https://example.invalid/shelfcat)"
    if contact:
        ua += f" contact: {contact}"
    return ua


class CachedHttp:
    def __init__(self, app, provider: str, *, transport: httpx.BaseTransport | None = None):
        self.app = app
        self.provider = provider
        cfg = app.config
        self.ttl = timedelta(days=cfg.get("providers.cache_ttl_days", 90))
        self.min_interval = float(cfg.get("providers.min_interval", 1.0))
        self.client = httpx.Client(
            timeout=float(cfg.get("providers.timeout", 15.0)),
            headers={"User-Agent": user_agent(cfg.get("providers.contact"))},
            transport=transport or app.overridden(f"http.{provider}") or app.overridden("http"),
            follow_redirects=True,
        )

    def get_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        *,
        cache_key: str | None = None,
        redact: set[str] = frozenset(),
    ) -> Any:
        """GET JSON; returns None for 404. Cached in api_cache (404s too)."""
        params = {k: v for k, v in (params or {}).items() if v is not None}
        key = cache_key or url + "?" + "&".join(
            f"{k}={v}" for k, v in sorted(params.items()) if k not in redact
        )
        db = self.app.db
        row = db.one(
            "SELECT status, response, fetched FROM api_cache WHERE provider=? AND key=?",
            (self.provider, key),
        )
        if row and timeutil.parse(row["fetched"]) + self.ttl > timeutil.utcnow():
            return json.loads(row["response"]) if row["status"] == 200 else None

        status, body = self._fetch(url, params)
        with self.app.write() as w:
            w.conn.execute(
                "INSERT OR REPLACE INTO api_cache (provider, key, status, response, fetched)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    self.provider,
                    key,
                    status,
                    json.dumps(body) if body is not None else None,
                    timeutil.now(),
                ),
            )
        return body if status == 200 else None

    def _fetch(self, url: str, params: dict[str, Any]) -> tuple[int, Any]:
        delay = 1.0
        last_err: Exception | None = None
        for attempt in range(3):
            wait = _last_call.get(self.provider, 0) + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            _last_call[self.provider] = time.monotonic()
            try:
                r = self.client.get(url, params=params)
            except httpx.HTTPError as e:
                last_err = e
            else:
                if r.status_code == 404:
                    return 404, None
                if r.status_code == 200:
                    try:
                        return 200, r.json()
                    except ValueError as e:
                        raise ProviderError(f"{self.provider}: invalid JSON from {url}") from e
                if r.status_code in (429, 500, 502, 503, 504):
                    last_err = ProviderError(f"{self.provider}: HTTP {r.status_code}")
                else:
                    raise ProviderError(f"{self.provider}: HTTP {r.status_code} for {url}")
            if attempt < 2:
                time.sleep(delay)
                delay *= 2
        raise ProviderError(f"{self.provider}: {last_err}") from last_err
