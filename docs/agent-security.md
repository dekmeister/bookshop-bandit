# Agent security

bookshop-bandit is driven by agents that read untrusted input: words on spines,
email bodies, filenames. The core enforces what it can; the rest is set in the
agent session's permissions.
The boundary the core enforces is drawn in [interfaces](diagrams/interfaces.md).

## Enforced by the core

- Feed-derived input only ever creates staged items or LLM tasks (SC-15).
- LLM task output is validated against `schema/llm/<kind>.json` before use;
  unknown fields are rejected, so an output cannot smuggle extra operations.
- `stage add --batch` input is validated against `schema/cli/stage-add.json`.
- No network listener is opened (SC-22).
- Every change is in the append-only event log with actor and source.

## Agent-side controls

Interactive sessions: allow only the commands the skills need.

```json
{
  "permissions": {
    "allow": [
      "Bash(bookshop-bandit context:*)", "Bash(bookshop-bandit tasks:*)", "Bash(bookshop-bandit vision prep:*)",
      "Bash(bookshop-bandit stage:*)", "Bash(bookshop-bandit audit:*)", "Bash(bookshop-bandit search:*)",
      "Bash(bookshop-bandit locations list:*)", "Bash(bookshop-bandit feeds process:*)"
    ]
  }
}
```

`bookshop-bandit feeds release` is left out on purpose: a person should confirm each
quarantined message before it is released. `feeds dismiss` is left out too; it only
hides a message, and only when the user asks.

`stage:*` includes `stage resolve` and `stage confirm`, which accept books. The skill
runs them only with the user's answers (`stage confirm` after one yes to a list of
titles). A session with no person to answer should not be able to run them: add
both to `deny`.

API providers (`openai-compat`) send one request per task with no tools, so the model can
only return text, which is validated like any other submit. The photos and messages do leave
the machine for the configured endpoint. `tasks:*` above lets a session run `tasks run`.

Headless agents (an agent session started by the timer) handle
untrusted input with no person watching. Run them with the allow-list above,
no network tools, no file writes outside a scratch directory, and set
`BOOKSHOP_BANDIT_ACTOR=agent:headless` so their changes are attributable.
