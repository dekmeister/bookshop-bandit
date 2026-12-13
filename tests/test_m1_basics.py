"""M1: identifiers, ISBNs, the normaliser, storage, licence and no-listener inspection."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

from bookshop_bandit_core.db import Database
from bookshop_bandit_core.errors import LockHeld
from bookshop_bandit_core.ids import is_uuid7, uuid7
from bookshop_bandit_core.isbn import isbn13_to_10, normalise_isbn
from bookshop_bandit_core.normalise import (
    normalise_person,
    normalise_publisher,
    sort_name,
    work_match_key,
)

REPO = Path(__file__).parent.parent


def test_uuid7_unique_ordered_and_versioned():
    ids = [uuid7() for _ in range(5000)]
    assert len(set(ids)) == len(ids)
    assert ids == sorted(ids)
    assert all(is_uuid7(i) for i in ids)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("978-1-5266-2242-6", "9781526622426"),
        ("ISBN 0-261-10221-4", "9780261102217"),
        ("026110221X", None),  # bad checksum
        ("9781526622427", None),
        ("5012345678900", None),  # EAN-13 but not an ISBN
        ("080442957X", "9780804429573"),
    ],
)
def test_normalise_isbn(raw, expected):
    assert normalise_isbn(raw) == expected


def test_isbn13_to_10():
    assert isbn13_to_10("9780261102217") == "0261102214"
    assert isbn13_to_10("9798886451740") is None


def test_author_normalisation_initials():
    forms = ["J.R.R. Tolkien", "J. R. R. Tolkien", "Tolkien, J.R.R.", "j r r tolkien"]
    assert {normalise_person(f) for f in forms} == {"j r r tolkien"}
    assert normalise_person("Ursula K. Le Guin") == "ursula k le guin"
    assert normalise_person("Gabriel García Márquez") == "gabriel garcia marquez"
    assert sort_name("J. R. R. Tolkien") == "Tolkien, J. R. R."
    assert sort_name("Martin Luther King Jr.") == "King, Martin Luther Jr."


def test_publisher_and_work_keys():
    assert normalise_publisher("HarperCollins Publishers Ltd") == normalise_publisher(
        "HarperCollins"
    )
    assert normalise_publisher("Penguin Books") == "penguin"
    assert work_match_key(
        "The Hobbit: or There and Back Again", "J.R.R. Tolkien"
    ) == work_match_key("Hobbit", "Tolkien, J. R. R.")


def test_migrations_and_wal(tmp_path):
    db = Database(tmp_path / "c.sqlite")
    applied = db.migrate()
    assert applied and db.user_version == applied[-1]
    assert db.migrate() == []
    assert db.scalar("PRAGMA journal_mode") == "wal"


def test_events_are_append_only(app):
    with app.write():
        app.log("test.event", "work", "x", {"a": 1})
    with pytest.raises(sqlite3.IntegrityError):
        app.db.conn.execute("UPDATE events SET action = 'x'")
    with pytest.raises(sqlite3.IntegrityError):
        app.db.conn.execute("DELETE FROM events")


def test_writer_lock(root):
    a = Database(root / "catalogue.sqlite", lock_timeout=0.1)
    b = Database(root / "catalogue.sqlite", lock_timeout=0.1)
    with a.write():
        with pytest.raises(LockHeld):
            with b.write():
                pass
    with b.write():
        pass


def test_mit_licence():
    text = (REPO / "LICENSE").read_text()
    assert text.startswith("MIT License")
    for pyproject in REPO.glob("packages/*/pyproject.toml"):
        assert 'license = "MIT"' in pyproject.read_text()


def test_no_network_listener_in_source():
    """SC-22: the management tools open no listening socket."""
    pattern = re.compile(
        r"\.listen\(|\.bind\(|HTTPServer|serve_forever|socketserver|asyncio\.start_server"
        r"|create_server"
    )
    offenders = []
    for path in REPO.glob("packages/*/src/**/*.py"):
        if pattern.search(path.read_text()):
            offenders.append(str(path))
    assert offenders == []
