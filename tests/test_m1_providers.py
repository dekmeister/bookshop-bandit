"""M1: Open Library and Google Books providers over mocked HTTP; caching; failure modes."""

from __future__ import annotations

import httpx
import pytest

from shelfcat_core import providers
from shelfcat_core.app import App
from shelfcat_core.errors import ProviderError
from shelfcat_core.providers.googlebooks import GoogleBooks
from shelfcat_core.providers.openlibrary import OpenLibrary

OL_EDITION = {
    "key": "/books/OL28155435M",
    "title": "Piranesi",
    "publishers": ["Bloomsbury Publishing"],
    "publish_date": "Sep 15, 2020",
    "number_of_pages": 272,
    "physical_format": "Hardcover",
    "works": [{"key": "/works/OL20893680W"}],
    "covers": [10519449],
    "isbn_10": ["1526622424"],
    "languages": [{"key": "/languages/eng"}],
}
OL_SEARCH = {
    "docs": [
        {
            "key": "/works/OL20893680W",
            "title": "Piranesi",
            "author_name": ["Susanna Clarke"],
            "author_key": ["OL1391085A"],
            "first_publish_year": 2020,
            "publisher": ["Bloomsbury"],
            "isbn": ["9781526622426"],
            "language": ["eng"],
            "cover_i": 10519449,
        }
    ]
}
GB_VOLUME = {
    "items": [
        {
            "id": "abc",
            "volumeInfo": {
                "title": "Piranesi",
                "authors": ["Susanna Clarke"],
                "publisher": "Bloomsbury Publishing",
                "publishedDate": "2020-09-15",
                "pageCount": 245,
                "language": "en",
                "industryIdentifiers": [{"type": "ISBN_13", "identifier": "9781526622426"}],
                "imageLinks": {"thumbnail": "http://books.google.com/x.jpg"},
            },
        }
    ]
}


def router(calls):
    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        assert "shelfcat/" in request.headers["user-agent"]
        path = request.url.path
        if path == "/isbn/9781526622426.json":
            return httpx.Response(200, json=OL_EDITION)
        if path == "/search.json":
            return httpx.Response(
                200,
                json=(
                    OL_SEARCH if request.url.params.get("isbn") != "9780000000002" else {"docs": []}
                ),
            )
        if path == "/books/v1/volumes":
            if "9781526622426" in request.url.params["q"] or "intitle" in request.url.params["q"]:
                return httpx.Response(200, json=GB_VOLUME)
            return httpx.Response(200, json={"totalItems": 0})
        return httpx.Response(404)

    return handle


@pytest.fixture
def netapp(root):
    (root / "config.toml").write_text(
        '[providers]\norder = ["openlibrary", "googlebooks"]\nmin_interval = 0\n'
    )
    a = App.open(root)
    calls: list[str] = []
    a.override("http", httpx.MockTransport(router(calls)))
    a.calls = calls
    yield a
    a.close()


def test_open_library_isbn_mapping(netapp):
    c = OpenLibrary(netapp).lookup_isbn("9781526622426")
    assert c.title == "Piranesi" and c.ol_work_key == "OL20893680W"
    assert c.authors[0].ol_author_key == "OL1391085A"
    assert c.year == 2020 and c.pages == 272 and c.format == "Hardcover" and c.language == "eng"
    assert c.publishers == ["Bloomsbury Publishing"]
    assert c.provider_ids["ol_edition_key"] == "OL28155435M"


def test_google_books_mapping(netapp):
    c = GoogleBooks(netapp).lookup_isbn("9781526622426")
    assert c.title == "Piranesi" and c.year == 2020 and c.pages == 245
    assert c.cover_url.startswith("https://")


def test_merge_field_by_field_with_provenance(netapp):
    c = providers.lookup_isbn(netapp, "9781526622426")
    assert c.pages == 272 and c.provenance["pages"] == "openlibrary"
    assert c.provider_ids["google_volume_id"] == "abc"
    assert c.provider == "openlibrary+googlebooks"


def test_cache_avoids_repeat_calls(netapp):
    providers.lookup_isbn(netapp, "9781526622426")
    n = len(netapp.calls)
    providers.lookup_isbn(netapp, "9781526622426")
    assert len(netapp.calls) == n
    assert netapp.db.scalar("SELECT count(*) FROM api_cache") >= 3


def test_unknown_isbn_returns_none(netapp):
    assert providers.lookup_isbn(netapp, "9780000000002") is None


def test_search(netapp):
    results = providers.search(netapp, "Piranesi", "Clarke")
    assert {c.provider for c in results} == {"openlibrary", "googlebooks"}


def test_network_failure_raises_provider_error(root, monkeypatch):
    (root / "config.toml").write_text('[providers]\norder = ["openlibrary"]\nmin_interval = 0\n')
    a = App.open(root)

    def boom(request):
        raise httpx.ConnectError("offline")

    a.override("http", httpx.MockTransport(boom))
    monkeypatch.setattr("shelfcat_core.providers.http.time.sleep", lambda s: None)
    with pytest.raises(ProviderError):
        providers.lookup_isbn(a, "9781526622426")
    a.close()
