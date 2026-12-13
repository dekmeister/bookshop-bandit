"""ISO 8601 UTC timestamps."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta


def utcnow() -> datetime:
    fake = os.environ.get("BOOKSHOP_BANDIT_FAKE_NOW")
    if fake:
        return parse(fake)
    return datetime.now(UTC).replace(microsecond=0)


def now() -> str:
    return fmt(utcnow())


def today() -> str:
    return utcnow().date().isoformat()


def fmt(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def plus(seconds: float) -> str:
    return fmt(utcnow() + timedelta(seconds=seconds))
