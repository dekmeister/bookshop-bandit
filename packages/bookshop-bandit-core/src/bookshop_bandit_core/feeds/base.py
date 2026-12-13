"""Feed and notifier ports (entry-point groups ``bookshop_bandit.feeds`` and ``bookshop_bandit.notifiers``)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Protocol

ALLOWED_TYPES = {
    "image/jpeg",
    "image/png",
    "image/heic",
    "image/heif",
    "text/plain",
    "application/json",
}
MAX_ATTACHMENT = 25 * 1024 * 1024


@dataclass
class Attachment:
    name: str
    mime_type: str
    size: int
    fetch: Callable[[], bytes] = field(repr=False)
    _data: bytes | None = field(default=None, repr=False)

    def data(self) -> bytes:
        if self._data is None:
            self._data = self.fetch()
        return self._data

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data()).hexdigest()


@dataclass
class Envelope:
    feed: str
    message_id: str  # stable across fetches
    received_at: str
    sender: str
    sender_verified: bool
    text: str = ""
    subject: str = ""
    route: str | None = None  # instance slug, e.g. from books+attic@
    location_hint: str | None = None
    attachments: list[Attachment] = field(default_factory=list)
    in_reply_to: list[str] = field(default_factory=list)  # message ids this replies to
    verification: dict[str, Any] = field(default_factory=dict)


class FeedSource(Protocol):
    name: str
    capabilities: set[str]  # attachments, routing, threading

    def fetch(self, cursor: str | None) -> Iterable[Envelope]: ...

    def ack(self, message_id: str, outcome: str) -> None:
        """Called only after the outcome is committed. outcome: processed|quarantined|unrouted.

        Raise if it did not work: it is reported, and tried again next run."""
        ...

    @property
    def cursor(self) -> str | None: ...

    # Optional, as a pair: message_ids() -> list[str], every id in the feed, and
    # get(message_ids) -> Iterable[Envelope]. With them, handled mail is not fetched again.
    #
    # Optional: find(message_id) -> Envelope | None, for feeds whose ack moves quarantined
    # mail out of reach of fetch(). Without it, a release looks through fetch().


@dataclass
class Report:
    id: str
    subject: str
    body: str
    message_id: str  # our Message-ID, so replies can be threaded back
    in_reply_to: str | None = None
    items: list[dict[str, Any]] = field(default_factory=list)


class Notifier(Protocol):
    name: str

    def send(self, report: Report, reply_to: str | None = None) -> str:
        """Deliver the report; return the thread reference replies will carry."""
        ...
