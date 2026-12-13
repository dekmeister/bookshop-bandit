# bookshop-bandit

An MIT-licensed, agent-first catalogue of physical books. Each **instance** (a
home, a laptop, a storage unit) owns one SQLite catalogue and publishes an
allow-listed public artefact. A separate viewer merges any number of them.

The design is in [docs/spec.md](docs/spec.md).

## Layout

| Path | What |
| --- | --- |
| `packages/bookshop-bandit-core` | Domain model, SQLite storage, services, plugin ports, JSON Schemas |
| `packages/bookshop-bandit` | The `bookshop-bandit` CLI, the primary interface for agents |
| `packages/bookshop-bandit-gui` | `bookshop-bandit-gui`, a local desktop editor |
| `skills/` | Claude Code skills and their shared material |
| `docs/` | Spec, guides and decision notes |
| `examples/` | Sample config, policy, profile and secrets files |
| `tests/` | pytest suite (offline) |

## Quick start

```sh
uv sync
export BOOKSHOP_BANDIT_INSTANCE=~/books/attic      # or pass --instance PATH
uv run bookshop-bandit init --slug attic
uv run bookshop-bandit locations add "Attic/Study/Case 2"
uv run bookshop-bandit add --isbn 9781526622426 --location "Study/Case 2"
uv run bookshop-bandit search clarke
uv run bookshop-bandit-gui
```

Every command accepts `--json` and `--instance PATH`. Config files are read from the
instance directory first, then from `~/.config/bookshop-bandit`.

## Docs

[Spec](docs/spec.md) · [spec notes](docs/spec-notes.md) · [operations](docs/operations.md) ·
[publishing](docs/publishing.md) · [profile](docs/profile.md) ·
[book providers](docs/providers.md) · [desktop editor](docs/gui.md) ·
[agent security](docs/agent-security.md) · [vision evaluation](docs/vision-eval.md) ·
[diagrams](docs/diagrams/README.md) ·
[shelf-photo skill](skills/shelf-photo/SKILL.md)

## Development

```sh
uv run pytest
uv run black .
```
