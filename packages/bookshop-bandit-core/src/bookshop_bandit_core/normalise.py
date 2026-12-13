"""The normaliser: deterministic string keys used for matching and merging.

Versioned with bookshop-bandit-core. Viewers compare ``match_keys`` only between
artefacts that share the same normaliser major version.
"""

from __future__ import annotations

import re
import unicodedata

NORMALISER_VERSION = "1.0.0"

_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_WS = re.compile(r"\s+")
_ARTICLES = ("the ", "a ", "an ")
_CORP_SUFFIXES = {
    "ltd",
    "limited",
    "inc",
    "incorporated",
    "llc",
    "plc",
    "co",
    "company",
    "corp",
    "corporation",
    "pty",
    "publishers",
    "publisher",
    "publishing",
    "publications",
    "group",
    "books",
    "press",
    "verlag",
    "editions",
    "and",
}
_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv"}


def fold(text: str | None) -> str:
    """Case-fold, strip diacritics and punctuation, collapse whitespace."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKD", text)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.casefold().replace("&", " and ").replace("ß", "ss")
    s = s.replace("'", "").replace("’", "")
    s = _PUNCT.sub(" ", s)
    return _WS.sub(" ", s).strip()


def normalise_title(title: str | None) -> str:
    s = fold(title)
    for art in _ARTICLES:
        if s.startswith(art) and len(s) > len(art):
            s = s[len(art) :]
            break
    return s


def _person_tokens(name: str) -> list[str]:
    name = name.strip()
    if "," in name:  # "Tolkien, J. R. R." -> "J. R. R. Tolkien"
        last, _, first = name.partition(",")
        if first.strip() and fold(first) not in _NAME_SUFFIXES:
            name = f"{first.strip()} {last.strip()}"
    # Initials: "J.R.R." and "J. R. R." and "JRR"? Only dotted forms are split.
    name = name.replace(".", " ")
    return fold(name).split()


def normalise_person(name: str | None) -> str:
    """'J.R.R. Tolkien' == 'J. R. R. Tolkien' == 'Tolkien, J.R.R.' -> 'j r r tolkien'."""
    if not name:
        return ""
    return " ".join(_person_tokens(name))


def sort_name(name: str | None) -> str:
    """'J. R. R. Tolkien' -> 'Tolkien, J. R. R.'"""
    if not name:
        return ""
    name = _WS.sub(" ", name.strip())
    if "," in name:
        return name
    parts = name.split(" ")
    if len(parts) == 1:
        return name
    suffix = ""
    if fold(parts[-1]) in _NAME_SUFFIXES and len(parts) > 2:
        suffix = " " + parts.pop()
    last = parts.pop()
    return f"{last}, {' '.join(parts)}{suffix}"


def surname(name: str | None) -> str:
    toks = _person_tokens(name or "")
    toks = [t for t in toks if t not in _NAME_SUFFIXES]
    return toks[-1] if toks else ""


def normalise_publisher(name: str | None) -> str:
    toks = fold(name).split()
    while len(toks) > 1 and toks[-1] in _CORP_SUFFIXES:
        toks.pop()
    return " ".join(toks)


def work_match_key(title: str | None, first_author: str | None) -> str:
    """Normalised title plus first-author sort name (fuzzy work key)."""
    main_title = (title or "").split(":")[0]
    return f"{normalise_title(main_title)}|{normalise_person(first_author)}"


def author_match_key(name: str | None) -> str:
    return normalise_person(name)


def publisher_match_key(name: str | None) -> str:
    return normalise_publisher(name)
