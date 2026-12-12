"""ISBN normalisation and checksum validation."""

from __future__ import annotations

import re

_STRIP = re.compile(r"[\s\-‐-―]")


def _clean(raw: str) -> str:
    s = _STRIP.sub("", raw or "").upper()
    if s.startswith("ISBN"):
        s = s[4:].lstrip(":")
    return s


def valid_isbn13(s: str) -> bool:
    if not re.fullmatch(r"\d{13}", s):
        return False
    total = sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(s[:12]))
    return (10 - total % 10) % 10 == int(s[12])


def valid_isbn10(s: str) -> bool:
    if not re.fullmatch(r"\d{9}[\dX]", s):
        return False
    total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(s))
    return total % 11 == 0


def isbn10_to_13(s: str) -> str:
    core = "978" + s[:9]
    total = sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(core))
    return core + str((10 - total % 10) % 10)


def isbn13_to_10(s: str) -> str | None:
    if not s.startswith("978"):
        return None
    core = s[3:12]
    total = sum((10 - i) * int(c) for i, c in enumerate(core))
    check = (11 - total % 11) % 11
    return core + ("X" if check == 10 else str(check))


def normalise_isbn(raw: str) -> str | None:
    """Return a valid ISBN-13 for ``raw`` (ISBN-10 or ISBN-13), or None."""
    s = _clean(raw)
    if len(s) == 13 and s[:3] in ("978", "979") and valid_isbn13(s):
        return s
    if len(s) == 10 and valid_isbn10(s):
        return isbn10_to_13(s)
    return None


def looks_like_isbn(raw: str) -> bool:
    """True when the input has the shape of an ISBN, valid checksum or not."""
    s = _clean(raw)
    return bool(re.fullmatch(r"97[89]\d{10}", s) or re.fullmatch(r"\d{9}[\dX]", s))


def clean_code(raw: str) -> str:
    return _clean(raw)
