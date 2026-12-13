"""M1: Open Library and Google Books providers over mocked HTTP; caching; failure modes."""

from __future__ import annotations

import httpx
import pytest

from bookshop_bandit_core import plugins, providers, staging
from bookshop_bandit_core.app import App
from bookshop_bandit_core.errors import ProviderError, UsageError
from bookshop_bandit_core.providers import BatchSearch, Candidate
from bookshop_bandit_core.providers.googlebooks import GoogleBooks
from bookshop_bandit_core.providers.openlibrary import OpenLibrary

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
        assert "bookshop-bandit/" in request.headers["user-agent"]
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
def netapp(root, monkeypatch):
    monkeypatch.setenv("BOOKSHOP_BANDIT_GOOGLEBOOKS_API_KEY", "test-key")
    (root / "config.toml").write_text(
        '[providers]\norder = ["openlibrary", "googlebooks"]\nmin_interval = 0\n'
        'contact = "books@example.org"\n'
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


def google_calls(app):
    return [u for u in app.calls if "googleapis" in u]


def failing(app, host, status):
    """Route ``host`` to ``status`` and everything else as usual."""
    handle = router(app.calls)

    def answer(request):
        if request.url.host == host:
            app.calls.append(str(request.url))
            return httpx.Response(status)
        return handle(request)

    app.override("http", httpx.MockTransport(answer))


def test_fallback_not_asked_when_first_provider_answers(netapp):
    c = providers.lookup_isbn(netapp, "9781526622426")
    assert c.provider == "openlibrary" and c.provenance["pages"] == "openlibrary"
    assert not google_calls(netapp)


def test_fallback_answers_when_first_provider_fails(netapp, monkeypatch):
    monkeypatch.setattr("bookshop_bandit_core.providers.http.time.sleep", lambda s: None)
    failing(netapp, "openlibrary.org", 503)
    assert providers.lookup_isbn(netapp, "9781526622426").provider == "googlebooks"


def test_rate_limited_provider_is_not_retried_and_reported_once(netapp, caplog):
    failing(netapp, "www.googleapis.com", 429)
    for isbn in ("9780000000002", "9780306406157"):
        providers.search(netapp, isbn, enough=lambda found: False)
    assert len(google_calls(netapp)) == 1
    assert [r.getMessage() for r in caplog.records] == [
        "book lookup failed: googlebooks: HTTP 429 (rate limited)"
    ]


def test_rate_limited_provider_is_asked_again_after_cooldown(netapp, monkeypatch):
    now = [1000.0]
    # Real timestamps from earlier tests would make pacing sleep against the fake clock
    monkeypatch.setattr("bookshop_bandit_core.providers.http._last_call", {})
    monkeypatch.setattr("bookshop_bandit_core.providers.http.time.monotonic", lambda: now[0])
    failing(netapp, "www.googleapis.com", 429)
    google = GoogleBooks(netapp)
    for title, later in (("one", 0), ("two", 899), ("three", 2)):
        now[0] += later
        with pytest.raises(ProviderError):
            google.search(title)
    assert len(google_calls(netapp)) == 2


def test_cache_avoids_repeat_calls(netapp):
    providers.lookup_isbn(netapp, "9781526622426")
    n = len(netapp.calls)
    providers.lookup_isbn(netapp, "9781526622426")
    assert len(netapp.calls) == n
    assert netapp.db.scalar("SELECT count(*) FROM api_cache") >= 2


def test_unknown_isbn_returns_none(netapp):
    assert providers.lookup_isbn(netapp, "9780000000002") is None


def test_search_stops_once_results_are_enough(netapp):
    results = providers.search(netapp, "Piranesi", "Clarke")
    assert {c.provider for c in results} == {"openlibrary"}
    assert not google_calls(netapp)


def test_search_asks_fallback_when_results_are_not_enough(netapp):
    results = providers.search(netapp, "Piranesi", "Clarke", enough=lambda found: False)
    assert {c.provider for c in results} == {"openlibrary", "googlebooks"}


def test_missing_google_key_is_flagged_but_not_fatal(netapp, monkeypatch, caplog):
    monkeypatch.delenv("BOOKSHOP_BANDIT_GOOGLEBOOKS_API_KEY")
    results = providers.search(netapp, "Piranesi", enough=lambda found: False)
    assert {c.provider for c in results} == {"openlibrary", "googlebooks"}
    assert "key=" not in google_calls(netapp)[0]
    assert ["no Google Books API key" in r.getMessage() for r in caplog.records] == [True]


def test_user_agents_and_pace_suit_each_source(netapp):
    ol, google = OpenLibrary(netapp).http, GoogleBooks(netapp).http
    assert ol.client.headers["user-agent"].endswith(" (books@example.org)")
    assert google.client.headers["user-agent"].endswith(" (gzip)")
    assert "books@example.org" not in google.client.headers["user-agent"]


@pytest.mark.parametrize("contact, interval", [("books@example.org", 0.35), (None, 1.0)])
def test_open_library_pace_depends_on_contact(root, contact, interval, caplog):
    line = f'contact = "{contact}"\n' if contact else ""
    (root / "config.toml").write_text(f"[providers]\n{line}")
    a = App.open(root)
    assert OpenLibrary(a).http.min_interval == interval
    assert bool(caplog.records) is (contact is None)
    a.close()


def test_redirects_are_paced_too(netapp, monkeypatch):
    paced = []
    monkeypatch.setattr(
        "bookshop_bandit_core.providers.http.CachedHttp._pace",
        lambda self, request: paced.append(1),
    )
    netapp.override(
        "http",
        httpx.MockTransport(
            lambda r: (
                httpx.Response(302, headers={"location": "/b.json"})
                if r.url.path == "/a.json"
                else httpx.Response(200, json={})
            )
        ),
    )
    OpenLibrary(netapp).http.get_json("https://openlibrary.org/a.json")
    assert len(paced) == 2


def test_network_failure_raises_provider_error(root, monkeypatch):
    (root / "config.toml").write_text('[providers]\norder = ["openlibrary"]\nmin_interval = 0\n')
    a = App.open(root)

    def boom(request):
        raise httpx.ConnectError("offline")

    a.override("http", httpx.MockTransport(boom))
    monkeypatch.setattr("bookshop_bandit_core.providers.http.time.sleep", lambda s: None)
    with pytest.raises(ProviderError):
        providers.lookup_isbn(a, "9781526622426")
    a.close()


def shelf(app, *docs, fail_batch=False):
    """Open Library holding ``docs``; a combined query returns all of them at once."""

    def answer(request):
        app.calls.append(str(request.url))
        if "googleapis" in request.url.host:
            return httpx.Response(200, json={"totalItems": 0})
        params = request.url.params
        if "q" in params:
            found = [] if fail_batch else list(docs)
            return httpx.Response(400 if fail_batch else 200, json={"docs": found})
        return httpx.Response(
            200, json={"docs": [d for d in docs if d["title"] == params["title"]]}
        )

    app.override("http", httpx.MockTransport(answer))


def doc(n, title, author):
    return {"key": f"/works/OL{n}W", "title": title, "author_name": [author]}


def add(app, *books):
    items = [{"title": t, "authors": [a] if a else []} for t, a in books]
    return staging.add_batch(app, {"items": items})["items"]


PIRANESI = doc(1, "Piranesi", "Susanna Clarke")
DUNE = doc(2, "Dune", "Frank Herbert")


def test_title_reads_are_searched_in_one_request(netapp):
    shelf(netapp, PIRANESI, DUNE)
    res = add(netapp, ("Piranesi", "Clarke"), ("Dune", "Frank Herbert"))
    assert len(netapp.calls) == 1
    q = httpx.URL(netapp.calls[0]).params["q"]
    assert q == "(title:(piranesi) AND author:(clarke)) OR (title:(dune) AND author:(herbert))"
    assert [[c["title"] for c in r["candidates"]] for r in res] == [["Piranesi"], ["Dune"]]


def test_batches_are_split_by_size(netapp):
    netapp.config.data["providers"]["batch_size"] = 2
    shelf(netapp, PIRANESI, DUNE)
    add(netapp, ("Piranesi", "Clarke"), ("Dune", "Herbert"), ("Piranesi", "S. Clarke"))
    assert [("q" in httpx.URL(u).params) for u in netapp.calls] == [True, True]


@pytest.mark.parametrize(
    "read",
    [
        ("Dune", "Herbert"),  # only a longer title in the pool
        ("Piranesi", "Someone Else"),  # same title, another author
        ("Piranesi", None),  # no author to check
    ],
)
def test_read_the_batch_does_not_answer_is_searched_alone(netapp, read):
    shelf(netapp, PIRANESI, doc(3, "Dune Messiah", "Frank Herbert"), DUNE | {"title": "x"})
    add(netapp, ("Dune Messiah", "Herbert"), read)
    alone = [httpx.URL(u).params.get("title") for u in netapp.calls if "openlibrary" in u]
    assert read[0] in alone


def test_failed_batch_falls_back_to_single_searches(netapp):
    shelf(netapp, PIRANESI, DUNE, fail_batch=True)
    res = add(netapp, ("Piranesi", "Clarke"), ("Dune", "Herbert"))
    assert [len(r["candidates"]) for r in res] == [1, 1]
    assert len(netapp.calls) == 3


def test_google_only_asked_when_nothing_is_plausible(netapp):
    shelf(netapp, PIRANESI)
    add(netapp, ("Piranesi", "Someone Else"))  # plausible, not confident
    assert not google_calls(netapp)
    add(netapp, ("Emma", "Austen"))
    assert len(google_calls(netapp)) == 1


# -- the provider port: third-party plugins load by name ---------------------------------


class ShelfListProvider:
    """A third-party plugin: answers from an ISBN list in its own config table."""

    built: list[tuple[str, dict]] = []

    def __init__(self, app, name, cfg):
        self.name = name
        self.titles = cfg["titles"]
        ShelfListProvider.built.append((name, cfg))

    def lookup_isbn(self, isbn13):
        title = self.titles.get(isbn13)
        return Candidate(provider=self.name, title=title, isbn13=isbn13) if title else None

    def search(self, title, author=None):
        return [Candidate(provider=self.name, title=t) for t in self.titles.values() if t == title]


class NoSearch:
    def __init__(self, app, name, cfg):
        self.name = name

    def lookup_isbn(self, isbn13):
        return None


@pytest.fixture
def thirdparty(monkeypatch):
    monkeypatch.setitem(
        plugins.BUILTIN["bookshop_bandit.providers"],
        "shelflist",
        "test_m1_providers:ShelfListProvider",
    )
    monkeypatch.setitem(
        plugins.BUILTIN["bookshop_bandit.providers"], "nosearch", "test_m1_providers:NoSearch"
    )
    ShelfListProvider.built = []


def test_plugin_provider_loads_by_name_with_its_own_config(root, thirdparty):
    (root / "config.toml").write_text("""
[providers]
order = ["fixture", "local"]
min_interval = 0

[providers.local]
plugin = "shelflist"
titles = {"9780306406157" = "Local History"}
""")
    a = App.open(root)
    assert [p.name for p in a.providers] == ["fixture", "local"]
    assert ShelfListProvider.built == [
        ("local", {"plugin": "shelflist", "titles": {"9780306406157": "Local History"}})
    ]
    found = providers.lookup_isbn(a, "9780306406157")  # not in the fixture: falls back
    assert found.title == "Local History" and found.provider == "local"
    assert found.provenance["title"] == "local"
    a.close()


def test_provider_without_the_port_is_refused_at_load(root, thirdparty):
    (root / "config.toml").write_text('[providers]\norder = ["nosearch"]\n')
    a = App.open(root)
    with pytest.raises(UsageError, match="does not implement BookProvider"):
        a.providers
    a.close()


def test_setting_is_not_taken_for_a_provider(root):
    (root / "config.toml").write_text('[providers]\norder = ["timeout"]\ntimeout = 5\n')
    a = App.open(root)
    with pytest.raises(UsageError, match="is a setting"):
        a.providers
    a.close()


def test_injected_provider_replaces_the_configured_one(app):
    fake = ShelfListProvider(app, "fixture", {"titles": {"9780306406157": "Injected"}})
    app.override("provider.fixture", fake)
    assert providers.lookup_isbn(app, "9780306406157").title == "Injected"


def test_only_a_batch_searching_first_provider_gets_batches(netapp):
    assert isinstance(OpenLibrary(netapp), BatchSearch)
    assert not isinstance(GoogleBooks(netapp), BatchSearch)
    netapp.providers = [GoogleBooks(netapp), OpenLibrary(netapp)]
    assert providers.search_batch(netapp, [("Piranesi", "Clarke"), ("Dune", "Herbert")]) == []
    assert not netapp.calls


def test_fixture_path_comes_from_its_table(root):
    (root / "books.json").rename(root / "shelf.json")
    (root / "config.toml").write_text(
        '[providers]\norder = ["fixture"]\n\n[providers.fixture]\npath = "shelf.json"\n'
    )
    a = App.open(root)
    assert providers.lookup_isbn(a, "9780261102217") is not None
    a.close()


def test_built_in_plugin_runs_under_another_name(netapp):
    netapp.config.data["providers"]["order"] = ["ol"]
    netapp.config.data["providers"]["ol"] = {"plugin": "openlibrary", "contact": "x@example.org"}
    netapp.providers = None
    c = providers.lookup_isbn(netapp, "9781526622426")
    assert c.provider == "ol"
    assert netapp.providers[0].http.client.headers["user-agent"].endswith(" (x@example.org)")
