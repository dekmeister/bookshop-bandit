# Instance profile

Skills are generic; household specifics live in two files in the instance
directory (or `~/.config/bookshop-bandit/`), returned by `bookshop-bandit context --json`.

## profile.toml (structured)

```toml
# Location used when a session, message or route gives none
default_location = "Attic/Study/Case 2"

# Plain words people use for locations
[aliases]
lounge = "Attic/Lounge"
"study shelves" = "Attic/Study/Case 2"

# Tags applied to every copy added under a location (groups must exist)
[location_tags]
"Attic/Kids Room" = ["owner:sam"]

# Skill preferences
questions = "batch"                 # or "inline"
skip_categories = ["magazines", "manuals", "photo albums"]
languages = ["eng", "fre"]
series_conventions = "Use the publisher's series numbering, not reading order."

# Per-instance threshold overrides (keys use underscores)
[thresholds]
match_auto_threshold = 0.9
match_margin = 0.1
match_read_confidence = 0.6
match_partial_confidence = 0.9
match_title_accept_confidence = 0.9
ingest_auto_accept = true
ingest_auto_accept_titles = true
```

## profile.md (free text)

House rules for agents, e.g.:

```markdown
- Cookbooks in the kitchen are owned by Alex unless signed.
- Treat anything in the "Loan" box as not ours: skip it.
```
