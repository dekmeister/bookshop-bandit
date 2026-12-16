# Book provider plugins

A book provider looks books up in one source: an ISBN to an edition, and a title and
author to candidate books. Open Library, Google Books and the offline `fixture`
provider are built in. Others, such as Trove, plug in through the
`bookshop_bandit.providers` entry-point group with no change to the core.

The port is in `bookshop_bandit_core.providers.base`; the HTTP helper is in
`bookshop_bandit_core.providers.http`.
Where the port sits among the others: [structure](diagrams/structure.md#plugin-ports).
How lookups feed the auto-accept rule: [ingestion](diagrams/ingestion.md).

## How the core uses providers

Providers are asked in `providers.order`. Later providers are only fallbacks:

- an ISBN lookup stops at the first provider that knows the ISBN;
- a title search stops once a result scores at least `match.plausible_threshold`;
- a provider that raises `ProviderError` is skipped, and the next one is asked. If every
  provider fails, the item is staged and retried on a later run.

The core scores, ranks and merges candidates itself. A provider only reports what its
source says.

## Configuration

```toml
# config.toml
[providers]
order = ["openlibrary", "trove"]
contact = "books@example.org"   # shared: sent to sources that ask clients to identify

[providers.trove]
plugin = "trove"                # optional: defaults to the name in `order`
region = "nsw"                  # anything else is the plugin's own setting
```

```toml
# secrets.toml (mode 600), or BOOKSHOP_BANDIT_TROVE_API_KEY
[trove]
api_key = "..."
```

The name in `order` is the provider's name: it is recorded in each candidate's
`provider` and provenance, and keys its cache and pace. `plugin` lets one plugin run
under two names, for example two fixture files. A name cannot be one of the
`[providers]` settings (`order`, `timeout`, `contact` and so on).

## The interface

The core builds a provider as `plugin(app, name, cfg)`, where `cfg` is its
`[providers.<name>]` table (or `{}`), and checks that the result is a `BookProvider`:

```python
class BookProvider(Protocol):
    name: str
    def lookup_isbn(self, isbn13: str) -> Candidate | None: ...
    def search(self, title: str, author: str | None = None) -> list[Candidate]: ...
```

- `lookup_isbn` gets a normalised, checked ISBN-13. Return `None` if the source does
  not know it.
- `search` returns matching books, best first, about 10 at most; `[]` if none. Titles and
  authors may come off a photo of a spine, so send them as plain words, never as query
  syntax.
- **Errors:** return `None` or `[]` for "no answer". Raise `ProviderError` (also exported
  from `providers.base`) when the source could not answer: network, HTTP error, quota.
  Raise nothing else for trouble at the source.

### Candidates

Fill a `Candidate` with what the source says and leave the rest empty; never guess.

| Field | Rule |
| --- | --- |
| `provider` | the provider's `name` |
| `title`, `subtitle` | as the source has them |
| `authors` | `AuthorRef(name=...)`, with `ol_author_key` or `wikidata_qid` if known |
| `isbn13`, `isbn10` | digits only, no hyphens |
| `year` / `first_published_year` | this edition / the work |
| `ol_work_key` | bare key, e.g. `OL45804W` |
| `cover_url` | https |
| `provider_ids` | the source's own ids, as strings, e.g. `{"trove_work_id": "123"}` |

`provenance` and `score` are filled by the core.

### Optional: batch search

A provider that can answer many title searches in one request also implements
`BatchSearch`:

```python
def search_batch(self, queries: list[tuple[str, str]]) -> list[Candidate]: ...
```

`queries` holds up to `providers.batch_size` (title, author) pairs from one photo. Return
the results pooled; the core matches them back to each pair and searches any pair the
pool does not clearly answer with `search`. Raise `ProviderError` if the batch fails: its
pairs are then searched one by one. Batches go to the first provider only.

## HTTP

Use `CachedHttp` for HTTP. It caches answers (404s too) in `api_cache`, keeps to a pace,
retries network errors and 5xx, raises `ProviderError` when it gives up, and stops asking
a source for `providers.rate_limit_cooldown` seconds after an HTTP 429.

```python
self.http = CachedHttp(app, name, agent=user_agent(contact), min_interval=1.0)
data = self.http.get_json(url, {"q": q, "key": self.key}, redact={"key"})  # None for 404
```

`min_interval` is the source's own pace in seconds; `providers.min_interval` overrides
it. `redact` keeps secrets out of the cache key. `user_agent(...)` gives
`bookshop-bandit/<version>` with any comments in brackets; send only what the source asks for.

## Example

```python
"""A provider for a made-up JSON API, in its own package."""

from bookshop_bandit_core.providers.base import AuthorRef, Candidate
from bookshop_bandit_core.providers.http import CachedHttp, user_agent

API = "https://books.example.org/api/search"


class ExampleBooks:
    def __init__(self, app, name, cfg):
        self.name = name
        self.key = app.config.secret(f"{name}.api_key")
        self.http = CachedHttp(app, name, agent=user_agent(), min_interval=0.5)

    def lookup_isbn(self, isbn13):
        found = self._query(f"isbn:{isbn13}", 1)
        return found[0] if found else None

    def search(self, title, author=None):
        words = " ".join(w for w in (title, author or "") if w)
        return self._query(words, 10)

    def _query(self, q, n):
        data = self.http.get_json(
            API, {"q": q, "limit": n, "key": self.key}, redact={"key"}
        )
        return [self._map(w) for w in (data or {}).get("books", [])]

    def _map(self, w):
        return Candidate(
            provider=self.name,
            title=w.get("title", ""),
            authors=[AuthorRef(name=a) for a in w.get("authors", [])],
            isbn13=w.get("isbn13"),
            provider_ids={"example_id": str(w["id"])},
        )
```

Register it in the plugin package's `pyproject.toml`:

```toml
[project.entry-points."bookshop_bandit.providers"]
examplebooks = "bookshop_bandit_examplebooks:ExampleBooks"
```

then add `"examplebooks"` to `providers.order`.

## Testing a provider

- Answer HTTP offline with `app.override("http.<name>", httpx.MockTransport(handler))`
  (or `"http"` for every provider); `CachedHttp` picks it up.
- Replace a configured provider with an object of your own with
  `app.override("provider.<name>", obj)`.
- Set `providers.min_interval = 0` in a test config so pacing does not slow the suite.

See `tests/test_m1_providers.py` for examples.

## LLM providers

Queued tasks (reading photos and messages) are done by the provider in `llm.provider`.
`interactive`, the default, leaves them for a Claude Code session, whose subagent models
are `llm.agent_models`. Any other provider does them unattended, from `bookshop-bandit run`
or `bookshop-bandit tasks run`.

`openrouter` is predefined. It needs only a key:

```toml
# secrets.toml
[llm.openrouter]
api_key = "sk-or-..."                       # or BOOKSHOP_BANDIT_LLM_OPENROUTER_API_KEY
```

```sh
bookshop-bandit tasks run --provider openrouter          # this time only
```

```toml
# config.toml
[llm]
provider = "openrouter"                     # always

[llm.providers.openrouter.models]
read_tile = "qwen/qwen3.8-flash"            # any vision model; other kinds use .model
redact_photo = "anthropic/claude-sonnet-5.5" # the privacy screen (the default)
```

Any other OpenAI-compatible endpoint is another table:

```toml
[llm.providers.local]
base_url = "http://localhost:11434/v1"      # e.g. Ollama
model = "some-vision-model"
concurrency = 1
```

For OpenAI itself, set `max_tokens = 0`, since its newer models reject that field (use
`extra_body = { max_completion_tokens = 32000 }`). A third-party package can add a
`plugin` under the `bookshop_bandit.llm` entry-point group.

Photos and messages are sent to the endpoint. For OpenRouter, only hosts that don't
collect data are used (`data_collection = "deny"`); `zdr = true` also requires zero data
retention.
