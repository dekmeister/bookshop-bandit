# Merge fixture: three instances

Published artefacts (`catalogue.json` shape, schema 1.0.0) from three
instances, the viewer's `instances.json`, and the result of the reference merge
(`bookshop_bandit_core.merge.merge`, run with now = 2026-12-12T00:00:00Z).
Regenerate with `uv run python scripts/make_merge_fixture.py`.

| Case | Where |
| --- | --- |
| Same work, different editions in different sources | *Piranesi*: hardback in attic, paperback in office |
| Same work in three sources | *The Hobbit*: one edition, a copy in each |
| Same ISBN, different `ol_work_key` (provider error) | *Cloud Atlas*: storage's provider data says OL99999W. ISBN wins; conflict reported |
| No ISBN and no Open Library key | *A Local History* by "J. Smith" / "J Smith": fuzzy match key |
| Field conflict | *A Local History* year 1950 vs 1951: newest build (office) wins; conflict reported |
| Private in one source, public in another | *The Dispossessed*: private in attic, public in storage, so it appears |
| Source offline for months | storage built 2026-10-01: listed under `report.stale` (over 30 days) |

Not in the files but covered by tests: duplicate `instance.id` (second
artefact rejected) and schema major mismatch (artefact skipped).
