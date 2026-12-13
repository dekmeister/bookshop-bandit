# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

A uv workspace (Python ≥3.12). Members are in `packages/*`, and the root project is not a package.

```sh
uv sync                                         # install all three packages + dev deps (incl. vision extras, PySide6)
uv run pytest                                   # full suite (offline)
uv run pytest tests/test_m4_staging.py -k name  # one file / one test
uv run black .                                  # formatter, line length 100
uv run bookshop-bandit --instance PATH ...      # the CLI
uv run bookshop-bandit-gui --instance PATH      # the desktop editor
uv run python scripts/make_merge_fixture.py     # regenerate fixtures/merge/ (for the viewer project)
```

Tests are named by milestone (`test_m1_*`, `test_m3_*` …). `tests/conftest.py` autouse-isolates
every test from the real config and instance via `BOOKSHOP_BANDIT_CONFIG_DIR` / `BOOKSHOP_BANDIT_INSTANCE`.
It also provides `root` (a fresh instance that uses the `fixture` book provider and `tests/fixtures/books.json`),
`app`, and `cli(*args)`, which runs the real CLI in-process with `--json` and returns `(exit_code, parsed_json)`.
GUI tests force `QT_QPA_PLATFORM=offscreen`. Set `BOOKSHOP_BANDIT_TEST_QPA` to override it.

## Architecture

Three packages, with all logic in core:

- **`bookshop-bandit-core`** (`bookshop_bandit_core`): domain, SQLite storage, services and plugin ports.
  No UI code.
- **`bookshop-bandit`** (`bookshop_bandit_cli`): Typer CLI, the primary interface for agents. The commands
  in `commands/*.py` are thin wrappers over core services. `output.py` sets the conventions: `--json`
  puts `{"ok": true, ...}` on stdout and logs go to stderr. The exit codes are `0` ok, `2` usage, `3`
  staged/needs input, `4` not found, `5` provider/network, `6` lock held (from `core/errors.py`).
- **`bookshop-bandit-gui`** (`bookshop_bandit_gui`): PySide6. `presenters/` is pure Python (one per screen,
  with a `Protocol` for its view), and `views/` holds passive Qt widgets. Writes and lookups go to the
  single worker thread in `runner.py`. Every user action is an `on_*` method decorated
  `@action("cli command", "--opts")` or `@navigation`. `tests/test_m6_parity.py` checks that each action
  has a real CLI equivalent, so a new GUI action needs a matching CLI command.

Core concepts that span several files:

- **Instance**: one directory holding `catalogue.sqlite` plus `config.toml`, `policy.toml`, `profile.toml`,
  `profile.md` and `secrets.toml`. Config is read from the instance dir first, then `$BOOKSHOP_BANDIT_CONFIG_DIR`.
  `App` (`app.py`) is the open instance plus its config and event log, and is passed to every service function.
- **Storage** (`db.py`): numbered migrations in `migrations/NNNN_name.sql` are applied on open. Writes go
  through `app.write()`, which takes a file lock plus `BEGIN IMMEDIATE`. It is re-entrant: nested writes share
  the outer transaction, so a whole operation commits or rolls back as one. Every change is logged with
  `app.log(...)` to an append-only event log (enforced by SQLite triggers) with actor and source.
- **Plugins** (`plugins.py`): entry-point groups `bookshop_bandit.{providers,llm,feeds,notifiers,publishers,
  targets,segmenters,text_readers}`. Built-ins are registered in `BUILTIN`, and third-party packages use the
  same groups. Book providers are built from `providers.order` in config. See docs/providers.md.
- **Staging** (`staging.py`): untrusted input (photos, feeds, agent reads) only ever creates *staged items*,
  which are matched against providers and then auto-accepted or held for review. Title-only reads never
  auto-accept. Nothing from a feed writes to the catalogue directly.
- **LLM task queue** (`tasks.py`): tasks of the kinds `read_regions`, `parse_text`, `parse_correction` and
  `audit_match` are claimed under a lease by an external agent or provider. Their output is validated against
  `schema/llm/<kind>.json` (unknown fields are rejected) and then applied by an `@applier(kind)`.
- **Schemas**: `schema/` at the root (and `skills/_shared/schemas`) are symlinks to
  `packages/bookshop-bandit-core/src/bookshop_bandit_core/schema/`. Edit them there. `schema/cli/*.json`
  are the CLI output shapes that skills depend on, and `tests/test_m4_contract.py` enforces them. When you
  change a `--json` output, update its schema.
- **Publishing** (`publish/`): policy-driven allow-list into a `PublicSnapshot` (`schema/public/`), then
  publishers and targets. The leak test in `test_m3_publish.py` checks that private data never reaches any
  publisher's output. `merge.py` merges several instances' artefacts.
- **Vision** (`vision/`): classical OpenCV segmentation plus barcodes/OCR behind ports. Thresholds still
  await the labelled eval set (docs/vision-eval.md).
- **`context`** (`context.py`): `bookshop-bandit context --json` gives generic skills everything that is
  specific to the household. Skills must stay generic and must not hard-code household details.

## Skills

The real procedure for the shelf-photo skill is `skills/shelf-photo/SKILL.md`, with shared material in
`skills/_shared/`. `.claude/skills/shelf-photo/SKILL.md` is only a pointer to it, so edit the former.
Agents write to the catalogue only through `stage` and `tasks submit`. `feeds release` needs a person to
confirm each message (docs/agent-security.md).

## Development workflow

- Develop on a separate branch, never directly on `main`. Make commits of a sensible size that group related
  work, not a stream of tiny ones.
- When the work is done and the user has reviewed it, merge it to `main` and delete the branch. Before
  merging, keep the branch's commits or squash them, whichever is simpler. `main` should not fill up with
  small commits.
- Several agents may be working in this repo at the same time. Commit only your own work, check
  `git status` before staging rather than adding everything, and raise overlaps with the user or the
  other agent before touching their changes.
- The user's global rule still applies: run `git add`, `commit`, `merge` or `push` only when the user asks
  for that specific action.

## Docs and conventions

- `docs/spec.md` is the reference design. Update it when the design changes, and mark unbuilt features
  *(planned)*. `docs/spec-notes.md` keeps the reasoning behind decisions. Items marked **question** there
  await an owner decision, so don't settle them yourself.
- Keep the README free of status. Status and roadmap belong in the spec's Milestones section.
- Examples and fixtures use made-up places (attic, office, storage), never real locations.
- Instance files, secrets, real photos and `/ISSUES_*.md` working notes are gitignored. Samples live in
  `examples/*.example.*`.
