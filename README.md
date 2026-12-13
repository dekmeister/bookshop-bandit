# bookshop-bandit

An MIT-licensed, agent-first catalogue of physical books. Each **instance** (a
home, a laptop, a storage unit) owns one SQLite catalogue and publishes an
allow-listed public artefact; a separate viewer merges any number of them.

See [SPEC.md](SPEC.md) for the design and [docs/spec-notes.md](docs/spec-notes.md)
for review notes and the decisions taken where the spec was open.

## Layout

| Path | What |
| --- | --- |
| `packages/bookshop-bandit-core` | Domain model, SQLite storage, services, normaliser, plugin ports |
| `packages/bookshop-bandit` | The `bookshop-bandit` CLI (Typer), the primary interface for agents |
| `packages/bookshop-bandit-gui` | `bookshop-bandit-gui`, a local desktop editor (PySide6) |
| `schema/` | JSON Schemas: public artefact, LLM task outputs, CLI shapes |
| `skills/` | Claude Code skills (`shelf-photo`) and shared material |
| `docs/` | Operations, agent security, spec notes |
| `tests/` | pytest suite (offline; providers use fixtures or mocked HTTP) |

## Quick start

```sh
uv sync
export BOOKSHOP_BANDIT_INSTANCE=~/books/attic      # or pass --instance PATH
uv run bookshop-bandit init --slug attic
uv run bookshop-bandit locations add "Attic/Study/Case 2"
uv run bookshop-bandit add --isbn 9781526622426 --location "Study/Case 2"
uv run bookshop-bandit search clarke
uv run bookshop-bandit context --json
```

Every command accepts `--json` (machine output on stdout, logs on stderr) and
`--instance PATH`. Exit codes: `0` ok, `2` usage error, `3` staged/needs input,
`4` not found, `5` provider/network failure, `6` lock held.

## Instance directory

```
<instance>/
  catalogue.sqlite      source of truth (WAL while running)
  config.toml           providers, thresholds, LLM provider, feeds, publish outputs
  policy.toml           visibility defaults and the publish allow-list
  profile.toml          aliases, default tags, skill preferences (structured)
  profile.md            free-text house rules for skills
  secrets.toml          tokens and keys (mode 600); or BOOKSHOP_BANDIT_* env vars
  data/                 photos, vision outputs, publish previews
```

Config files are looked up in the instance directory first, then in
`$BOOKSHOP_BANDIT_CONFIG_DIR` (default `~/.config/bookshop-bandit`).
Sample files are in [`examples/`](examples/).

## Status

MVP milestones done: **M1** core, **M4** staging/vision/LLM tasks, **M3**
publish, **M5** feeds and notifications. Since then: **M6** desktop editor. Not
yet: M8 multi-instance extras (transfer, peers, link/unlink, more publishers and
LLM providers), M7 audit, M2 barcode scanner sessions. The vision thresholds still need the
labelled evaluation set (docs/vision-eval.md).

Further docs: [desktop editor](docs/gui.md), [operations](docs/operations.md), [publishing](docs/publishing.md),
[profile](docs/profile.md), [book provider plugins](docs/providers.md), [agent security](docs/agent-security.md),
[vision evaluation](docs/vision-eval.md), skill: [shelf-photo](skills/shelf-photo/SKILL.md).

## Development

```sh
uv run pytest
uv run black .
```
