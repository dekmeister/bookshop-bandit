"""HTTP for book providers, built-in or plugin: api_cache, pacing, retry and 429 cooldown.

    self.http = CachedHttp(app, name, agent=user_agent(contact), min_interval=1.0)
    data = self.http.get_json(url, params, redact={"key"})   # None for a 404

``get_json`` caches answers (404s too) in ``api_cache`` for ``providers.cache_ttl_days``,
keeps to ``min_interval`` between requests (``providers.min_interval`` overrides it),
retries network errors and 5xx, and raises ``ProviderError`` when it gives up. After an
HTTP 429 it skips the source for ``providers.rate_limit_cooldown`` seconds. Tests can
inject an ``httpx`` transport with ``app.override("http.<name>", ...)``.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import timedelta
from typing import Any

import httpx

from .. import __version__, timeutil
from ..errors import ProviderError

log = logging.getLogger(__name__)

_last_call: dict[str, float] = {}


def user_agent(*comments: str | None) -> str:
    """'bookshop-bandit/0.1.0', followed by any comments in brackets."""
    ua = f"bookshop-bandit/{__version__}"
    extra = "; ".join(c for c in comments if c)
    return f"{ua} ({extra})" if extra else ua


class CachedHttp:
    def __init__(
        self,
        app,
        provider: str,
        *,
        agent: str | None = None,
        min_interval: float = 1.0,
        transport: httpx.BaseTransport | None = None,
    ):
        """``min_interval`` is the source's own pace; ``providers.min_interval`` overrides it."""
        self.app = app
        self.provider = provider
        cfg = app.config
        self.ttl = timedelta(days=cfg.get("providers.cache_ttl_days", 90))
        configured = cfg.get("providers.min_interval")
        self.min_interval = float(min_interval if configured is None else configured)
        self.cooldown = float(cfg.get("providers.rate_limit_cooldown", 900))
        self.blocked_until = 0.0
        self.warned = False
        self.client = httpx.Client(
            timeout=float(cfg.get("providers.timeout", 15.0)),
            headers={"User-Agent": agent or user_agent()},
            # A request hook also runs for each redirect, so every request is paced
            event_hooks={"request": [self._pace]},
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

        try:
            status, body = self._fetch(url, params)
        except ProviderError as e:
            # A fallback can hide the failure from the caller, so report the first one here
            if not self.warned:
                self.warned = True
                log.warning("book lookup failed: %s", e)
            raise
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

    def _pace(self, request: httpx.Request | None = None) -> None:
        wait = _last_call.get(self.provider, 0) + self.min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call[self.provider] = time.monotonic()

    def _fetch(self, url: str, params: dict[str, Any]) -> tuple[int, Any]:
        if time.monotonic() < self.blocked_until:
            raise ProviderError(f"{self.provider}: skipped after HTTP 429")
        delay = 1.0
        last_err: Exception | None = None
        for attempt in range(3):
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
                if r.status_code == 429:
                    # Retrying only spends more quota, so leave this provider alone for a while
                    asked = r.headers.get("retry-after", "")
                    wait = max(self.cooldown, int(asked) if asked.isdigit() else 0)
                    self.blocked_until = time.monotonic() + wait
                    raise ProviderError(f"{self.provider}: HTTP 429 (rate limited)")
                if r.status_code in (500, 502, 503, 504):
                    last_err = ProviderError(f"{self.provider}: HTTP {r.status_code}")
                else:
                    raise ProviderError(f"{self.provider}: HTTP {r.status_code} for {url}")
            if attempt < 2:
                time.sleep(delay)
                delay *= 2
        raise ProviderError(f"{self.provider}: {last_err}") from last_err
