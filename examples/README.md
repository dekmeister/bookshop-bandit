# Sample files

Copy a sample into the instance directory (or `~/.config/bookshop-bandit/`),
drop `.example` from its name and edit it. The real files hold private details,
so keep them out of the repository.

| Sample | Becomes | Holds |
|---|---|---|
| `config.example.toml` | `config.toml` | Feeds, sender addresses, publish targets |
| `secrets.example.toml` | `secrets.toml` (mode 600) | API tokens and keys |
| `policy.example.toml` | `policy.toml` | What may be published |
| `profile.example.toml` | `profile.toml` | Default locations, aliases, tags |
| `profile.example.md` | `profile.md` | House rules for agents |
| `labels.example.json` | `eval/labels.json` | Labelled photos for `vision eval` |

See `docs/operations.md`, `docs/publishing.md`, `docs/profile.md` and
`docs/vision-eval.md`.
