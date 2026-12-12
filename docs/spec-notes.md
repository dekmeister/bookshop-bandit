# Spec review notes and implementation decisions

Notes from reviewing SPEC.md (Dec 12, 2026) while building the MVP
(M1, M4, M3, M5). Each item says what the spec left open or inconsistent and
what was decided. Items marked **question** need an owner decision.

## Inconsistencies found in the spec

1. **`ol_work_id` vs `ol_work_key`.** "Book data providers → ISBN path" says
   `ol_work_id`; the data model says `ol_work_key`. Implemented as `ol_work_key`.
2. **Duplicate rule: ISBN or work?** The data model says "already owned?" is
   answered at work level (a different edition is still a double-up), but the
   auto-accept rule and SC-08 only mention the same ISBN. Implemented: same ISBN
   held, or any edition of the same work held, flags `POSSIBLE_DUPLICATE`.
   **question:** confirm the work-level rule is wanted for auto-accept.
3. **`publishers` has no `visibility` column** in the data model, but the policy
   says publishers are public by default with per-row overrides. Added the column.
4. **Milestone numbering** runs M1, M4, M3, M5 for the MVP; SC-08 (barcode
   duplicates) is M2 but the duplicate rule is needed from M1 (`add --isbn`) and
   M4 (staging). The rule is implemented in core from M1; the `scan` and
   `import isbns` commands remain M2.
5. **Locations need aliases** ("location tree with aliases", `locations alias`)
   but the `locations` table has no aliases column. Added `aliases` (JSON).
6. **`ingest_items` has no location field.** The location is kept inside `raw`.
7. **Config location.** The spec puts `profile.toml` in `~/.config/shelfcat/`
   "per instance", which cannot hold two instances on one host. Config files are
   read from the instance directory first, then `~/.config/shelfcat/`.

## Decisions where the spec was open

- **Visibility columns are nullable.** `NULL` means "no override; use the table
  default from `policy.toml`". `set-visibility ID default` clears an override.
  Tag groups are always explicit (default `private`).
- **Event log** is append-only, enforced by SQLite triggers. `import json` is a
  rebuild, not a change, so it writes no events and keeps the exported log.
- **JSON export** dumps every table except `api_cache` (a cache) with raw column
  values, sorted by primary key, so export → import → export is byte-identical.
- **`remove ID`**: a copy is marked `removed` (history kept); a work or edition
  with no copies is deleted; other entities use `merge`.
- **Author resolution**: an exact normalised name whose external key disagrees
  with ours is treated as a different person and flagged `AUTHOR_AMBIGUOUS`.
  Near matches (≥0.88 similarity, or same surname with compatible initials) are
  flagged and created as a new author; nothing is merged silently. Merging is
  `authors merge KEEP DROP`, which keeps the dropped name as an alias.
- **Location resolution** accepts an id, a profile alias, a full path, or a path
  relative to any node ("Study/Case 2"), and fails as ambiguous rather than
  guessing between sites.
- **Default tags** from the profile: `[location_tags] "Attic/Study" =
  ["owner:alex"]` applies to copies created anywhere under that path; groups
  that don't exist are skipped.
- **User-Agent** for Open Library is `shelfcat/<version> (personal book
  catalogue)`; a contact can be added with `providers.contact`. No personal
  details are sent by default.
- **A `fixture` provider** answers from a JSON file. It powers the offline test
  suite and evaluation runs, and is handy for demos.
- **`instance fork`** copies the database and assigns a new instance ID; entity
  IDs are kept, so copies seeded from another source share IDs with it (as with
  a transfer). **question:** should fork instead re-key copies?
