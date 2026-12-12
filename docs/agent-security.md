# Agent security

shelfcat is driven by agents that read untrusted input: words on spines,
email bodies, filenames. The core enforces what it can; the rest is set in the
agent session's permissions.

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
      "Bash(shelfcat context:*)", "Bash(shelfcat tasks:*)", "Bash(shelfcat vision prep:*)",
      "Bash(shelfcat stage:*)", "Bash(shelfcat audit:*)", "Bash(shelfcat search:*)",
      "Bash(shelfcat locations list:*)", "Bash(shelfcat feeds process:*)"
    ]
  }
}
```

`shelfcat feeds release` is left out on purpose: a person should confirm each
quarantined message before it is released.

Headless agents (a non-interactive provider started by the timer) handle
untrusted input with no person watching. Run them with the allow-list above,
no network tools, no file writes outside a scratch directory, and set
`SHELFCAT_ACTOR=agent:headless` so their changes are attributable.
