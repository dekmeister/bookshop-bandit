# Publishing

Pipeline: one allow-listed `PublicSnapshot` → publisher plugins render it →
target plugins push the files. Privacy is enforced once, in the snapshot.
Diagram: [publish and merge activity](diagrams/publish-merge.md).

## policy.toml

```toml
[tables]            # table defaults; rows override with `bookshop-bandit set-visibility ID public|private|default`
works = "public"
editions = "public"
authors = "public"
publishers = "public"
series = "public"
copies = "private"
locations = "private"

[tag_groups]
allow = ["genre"]   # a group's tags publish only if the group is public AND listed here

[public]
copy_count = true   # per-edition count of held copies (copies with an explicit private override never count)
formats = true      # publish edition format
show_site = false   # publish the site name (top-level location) holding copies

[columns]           # column allow-list; anything unlisted (including future columns) is never published
works = ["id", "title", "subtitle", "first_published_year", "language", "ol_work_key", "wikidata_qid", "series_index"]
editions = ["id", "isbn13", "isbn10", "year", "format", "pages", "language", "cover_url"]
authors = ["id", "name", "sort_name", "ol_author_key", "wikidata_qid"]
publishers = ["id", "name", "wikidata_qid"]
series = ["id", "name", "ol_series_key"]
```

Parent visibility wins: a public edition of a private work is excluded; a work
with no public editions is still published at work level. Private authors are
left out of a work's author list and are never used to build match keys.

## config.toml

```toml
[publish]
auto = false        # `bookshop-bandit run` builds a preview and diff; pushing needs `bookshop-bandit publish` or auto = true

[[publish.outputs]]
name = "nfs"
format = "json"
target = "rsync:nfs:/instances/attic/"
ssh_key = "~/.ssh/bookshop_bandit_publish"   # restrict this key to one path on the server

[[publish.outputs]]
name = "local-copy"
format = "json"
target = "local:/srv/www/instances/attic"
```

`bookshop-bandit publish --dry-run` builds `data/publish/preview/<name>/` and a diff
against the last push. Targets write to temporary names and rename, manifest
last; rsync uses `--delay-updates`.

## Artefact contract

`catalogue.json` follows `schema/public/public.schema.json`; `manifest.json`
carries the instance block and the SHA-256 of each file. The viewer's merge
rules are implemented in `bookshop_bandit_core.merge` and exercised by
`fixtures/merge/`.
