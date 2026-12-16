# Spec review notes and implementation decisions

Notes from reviewing the original spec (Dec 12, 2026) while building the MVP
(M1, M4, M3, M5) and M6. Each item says what the spec left open or inconsistent and
what was decided. Settled decisions are folded into [spec.md](spec.md); this file
keeps the reasoning. Items marked **question** need an owner decision.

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
7. **Config location.** The spec puts `profile.toml` in `~/.config/bookshop-bandit/`
   "per instance", which cannot hold two instances on one host. Config files are
   read from the instance directory first, then `~/.config/bookshop-bandit/`.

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
- **User-Agent** is `bookshop-bandit/<version>`. Open Library also gets
  `providers.contact`, as its API guidance asks, which raises our pace there from
  1 request a second to about 3. Google Books gets `(gzip)`, which it needs to
  compress responses, and no contact. No personal details are sent by default,
  and a missing contact is flagged on stderr. `providers.min_interval` overrides
  both paces.
- **Later providers are fallbacks.** An ISBN lookup stops at the first provider
  that knows the book; a title search stops once a result scores at least
  `match.plausible_threshold` (0.7). So gaps in the first answer (page count, say) are no longer
  filled from the next provider. Open Library stays first: it has no daily quota
  and supplies work keys.
- **Title reads are searched together.** A batch (one photo's reads) is sent to
  Open Library's `search.json` as combined queries of `providers.batch_size` (20)
  reads. A read takes its candidates from the pooled results only if they include
  its exact title by that author; otherwise, or with no author read, it is
  searched on its own.
- **HTTP 429** is not retried. The provider is skipped for
  `providers.rate_limit_cooldown` seconds (default 900) in that process, and each
  provider's first failure is logged to stderr.
- **API keys are optional.** Only Google Books takes one. Without it, lookups
  still run anonymously and a warning on stderr says so.
- **Book providers are plugins like feeds.** The core builds each name in
  `providers.order` as `plugin(app, name, cfg)` from its own `[providers.<name>]`
  table (`plugin` defaults to the name), and refuses at load one that is not a
  `BookProvider`. Batch search is the optional `BatchSearch` port. Secrets go
  under `[<name>]` in secrets.toml. `providers.contact` stays shared, and
  `providers.fixture_path` still works beside `[providers.fixture] path`. Guide:
  docs/providers.md.
- **A `fixture` provider** answers from a JSON file. It powers the offline test
  suite and evaluation runs, and is handy for demos.
- **`instance fork`** copies the database and assigns a new instance ID; entity
  IDs are kept, so copies seeded from another source share IDs with it (as with
  a transfer). **question:** should fork instead re-key copies?

## M4: staging, vision and LLM tasks

- **`add --isbn` goes through `ingest()`** like every other channel: accepted
  (exit 0) or staged with reason codes (exit 3). `--allow-duplicate` confirms a
  further copy up front.
- **Title-only inputs never auto-accept** (superseded 2026-12-13, below). The
  auto-accept rule required a valid ISBN, so a confident spine reading with a
  single match was staged with `NO_ISBN` and resolved with one word. A barcode
  read from a photo counts as an ISBN. This met SC-14 (zero false auto-accepts) by
  construction.
- **Network down** leaves an item in state `pending` (not a human question);
  `stage retry` (and `run`) retries it.
- **Short answers** (`2`, `skip`, `yes`, a year, `hardback`, an ISBN) are
  interpreted in the core. Anything else raises exit 3, for a
  `parse_correction` task (M5).
- **Task failures**: an invalid output returns to the queue; after
  `llm.max_attempts` it becomes `failed`, which only the interactive provider
  claims. A failure is not retried within the same run.
- **read_regions output** gains `same_book_as` (the segmenter over-split one
  spine) and `not_a_book` (bookends, boxes) besides the spec's `split`, `missed`
  and `unreadable`.
- **`photo_regions.index`** is stored as `idx` (`index` is an SQL keyword).
- **`photos`** gains `location_id` and `prep_dir`; `llm_tasks` gains `error` and
  `dedupe_key` (one read_regions task per photo).
- **Schemas** live in the core package (`bookshop_bandit_core/schema/`) so they ship
  with it; the repo's `schema/` is a symlink to them.
- **Vision**: classical OpenCV, working up from book edges rather than down
  from shelf boards: long straight segments (LSD) on a coarse grid make
  upright and flat-stack blocks, cut where books' edges stop (a board) and
  each straightened by its own lean. Upright books are split at boundaries
  scored on edge cover and colour change, each allowed a slight lean of its
  own; flat piles are tracked strip by strip, since piles side by side hold
  books of different thicknesses. Plain areas (board, wall, a paper bag) are
  dropped. Within a pile regions run top to bottom, so region numbers and
  `missed.after` follow reading order. OCR is batched: one Tesseract process per ~25 crops, both
  rotations. HEIC needs `pillow-heif` (optional). RapidOCR is optional.
- **Evaluation set**: four labelled real photos (kept outside the repo) and
  five synthetic cases that reproduce their failures; see docs/vision-eval.md.
  Recall is about 0.7 on real photos, short of the 0.9 target.
- **`PARTIAL_SPINE`** is narrower than the spec: a `split` or `missed` book is
  flagged only without a title or below `match.partial_confidence` (0.9), and
  always when a split region's barcode was copied to it (it belongs to one of
  the books at most).

Decided 2026-12-13, after the first real shelf-photo run (185 items, none
accepted, every one flagged):

- **Lookups before the lock.** The run's submits held the write lock for minutes
  while they looked books up, so `tasks next`, the GUI and the timer got exit 6.
  A submit now does the lookups first and then stages everything in one short
  transaction. Duplicate, author and location checks stay inside it, because
  earlier items in a batch affect later ones. The alternative was to stage at
  once and fill in lookups later, but that makes the skill collect the results in
  a second step. The cache of lookups now survives a failed submit.
- **Overlapping submits.** `submit` read the task's status before taking the lock,
  so a retry of a submit that seemed to fail could apply the output twice. It now
  checks again under the lock.
- **Compact output.** A submit printed every item twice plus the task's own
  output (about 300 KB for 80 items). The output is now counts, review groups and
  one line per question, with `--full` for every item.
- **Duplicate Open Library works.** Open Library often has several work records
  for one book. Grouped only by work key, they tied on score and gave
  `MULTIPLE_CANDIDATES` for about 70 of the run's items. Candidates are now
  grouped by work key and by main title plus the first author's surname.
- **Confirming clear matches.** Decided: one yes per group, after the person has
  seen the titles (`stage confirm`). Auto-accepting exact title and author
  matches was rejected because it breaks "title-only never auto-accepts" (SC-14).
  Spine matches identify the work, not the edition. The owner accepts that books
  confirmed this way usually have no edition or ISBN.

Decided 2026-12-13, after the first full run (11 photos, 740 items, none accepted):

- **Unambiguous title reads auto-accept.** The owner changed the design: confirming
  hundreds of clear matches by hand is not worth it. A title-only read is accepted
  unless something is ambiguous: the reader is unsure (below
  `match.title_accept_confidence`, 0.9, or flagged `PARTIAL_SPINE`/`LOW_CONFIDENCE`),
  no author was read, or more than one work matches the reading exactly. Different
  editions of one work are not ambiguity, as the duplicate rule is already at work
  level and spine matches never named the edition.
  - **SC-14 is no longer met by construction.** A confidently wrong reading that
    names a real book by the author read is now accepted. The target of zero false
    auto-accepts stands, but it is measured: `vision eval` counts them with the
    same `auto_accept_hold` the ingest uses, and the evaluation test now checks the
    counting rather than a guarantee. The defence is the reader: confidence 0.9 or
    more means the whole title and the author were read on the spine, not completed
    from memory.
  - **The reading decides between works.** A runner-up that is a different work
    whose title the spine does not show (a two-book set, an omnibus, a study guide,
    a translation, a record with junk in its title) no longer makes the item
    `MULTIPLE_CANDIDATES`. Only another exact title-and-author match does. Without
    an author, a title alone ("Letters from London") is held.
  - **Measured on the 740 staged items** (`stage recheck --dry-run`, on a copy):
    449 would be accepted. Held: 154 no single match, 50 possible duplicates, 33
    partial spines, 30 without an author, 15 below 0.9, 9 other. Of the 449,
    every one that could be checked against a labelled photo of the same bookcase
    was right (37 of 37 on the labelled photos, 109 more against labels of the
    other shot); about 300 had no labels to check against.
  - **A book open in staging is a possible duplicate.** A reshoot stages the same
    books again before either is accepted. Only the same ISBN was checked; now an
    open item whose top candidate (score at least `match.plausible_threshold`) is
    the same work also flags `POSSIBLE_DUPLICATE` (`staged_same_work`). Until reshoots
    can be told from second copies, both are held for a person.
  - **`stage recheck`** applies the current rules to open items from their stored
    candidates, without lookups, so the change can be tried with `--dry-run` and
    later applied to items staged under the old rule.
  - Not applied to the live instance's 740 items until reshoots can be told from
    second copies. Decided 2026-12-14: see "Reconciling sightings" below.
- **Smaller fixes from the run.** An unreadable book outside every region can be
  reported (`missed` with `unreadable`), and `after` is kept on the item; before,
  it was dropped. `photos locate` sets a photo's location for all its open items
  at once (they had arrived as the site only). `tasks next` leaves out empty region
  fields, about half the output.

### LLM tiles (decided 2026-12-13)

The classical segmenter labelled about 56% of its regions on the first 11 real photos as
`not_a_book` and missed 171 books. A trial on the hardest photo (frames, a run of 30
identical Time-Life spines, flat piles, a magazine stack), with one subagent per
ruler-framed tile, found about 115 real books where the segmenter had found about 33. It
boxed each of the 30 series spines separately, where the segmenter had made 3 boxes.
Overlapping tiles placed the same book within about 5 px of each other. The owner chose
to build it.

- **Separate, not a `Segmenter`.** The LLM reads as it outlines, so it doesn't fit the
  port (geometry in, crops out, reading later). It is a second pipeline under
  `vision/tiles/`, picked by `vision.pipeline`. The classical code is unchanged.
- **Reading in the same pass**, at the owner's request: a spine is seen once, at full
  resolution, with its neighbours. This also removes the second `read_regions` pass,
  which loaded an overview and every contact sheet into one session.
- **Coordinates come from a ruler labelled in full-photo pixels.** The reader never
  converts from tile coordinates, and a provider that scales the image doesn't shift
  anything.
- **Merge rules from the trial.** Plain union-find chained 14 touching spines into one
  box, so two boxes from one tile are never merged. Flat books are ~30 px thick, so a
  15 px error kills polygon overlap and they need an axis test. A cut-off fragment reads
  a different part of the spine ("TIME-LIFE BOOKS" against "GREAT CITIES/CAIRO"), so
  its text can't veto a match.
- **Guesses are dropped, not staged.** The doubtful boxes in the trial were all
  guesses at books behind photo frames, each with `box_confidence` ≤ 0.5 and seen by one
  tile. They are kept in the manifest's `dropped` list for review.
- **Confidence caps keep SC-14:** 0.6 where whole views disagree, 0.8 where most of
  the covering tiles missed the book. `PARTIAL_SPINE` where no tile saw it whole.
- **Subscription first, extensible.** Tiles are `read_tile` tasks in the queue. The
  instructions travel in the task input, so an API `LLMProvider` (M8) can do them unchanged.
  In Claude Code the skill claims every tile (`tasks next --all`, which lists the tasks
  without their inputs) and gives each to a subagent that reads its own task and
  submits it. The orchestrating session never loads a tile image.
- **Overlap at least a spine long** (2026-12-14). With 400 px (520–640 in practice, as tiles
  are spread evenly) many 700–900 px spines on real photos were never whole in any tile.
  A longer overlap at full resolution meant 12 tiles a photo instead of 6. Scaling a 12 MP
  photo down about 7% for tiling keeps 6; the spines given up as unreadable were blurred
  anyway.
- **Reviewers never complete from memory** (2026-12-14). Reviewers filled in authors and
  cut-off titles from what they knew, and a confident reading is accepted unchecked. Haiku
  stays the tile reader.
- **Sonnet reads, Opus reviews** (owner, 2026-12-13). On the trial photo, Sonnet tile
  readers were about 3× faster than Opus but found 92 books against ~115. Most of the
  misses were books cut off at a tile edge, left for the neighbouring tile (despite the
  instructions), and a run of upright cookbooks at the photo's bottom edge. Opus
  re-reading every tile would cost the whole of the saving, so the review is aimed. The
  core picks the spots from signals it already has (support, disagreement, confidences,
  dropped guesses, readers' `skipped` areas). The reviewer sees about 12.5k image tokens
  (an overview plus at most 8 patches) instead of about 27k for the six tiles, and lists
  changes only, so its output stays short. Nothing is staged before the review, so a
  reviewer's correction never has to undo a staged item.
- **Haiku reads, Sonnet reviews** (owner, 2026-12-13), replacing Sonnet and Opus, to cut
  cost. Not yet measured: compare books found and confident misreadings with the figures
  above. The review looks closely only at flagged spots, so it may not recover books a
  reader never marked. Both are defaults of `llm.agent_models`, which the skill reads
  from `context`.
- **API providers** (owner, 2026-12-13): tasks can be done interactively or unattended.
  The Claude Code skill stays on the subscription; `openai-compat` runs the same tasks
  against any OpenAI-compatible endpoint, OpenRouter first, with the model set per task
  kind. One request per task and no tools, so untrusted input reaches nothing that can
  act. The schema is sent without `strict`, which rejects optional fields; `submit`
  validates it anyway. A provider failure (key, credit, network) stops the run and costs
  no task attempt. The default OpenRouter models have not been tried on real photos.
- **Task kinds are no longer a CHECK constraint** (migration 0005). A new kind, built-in
  or a plugin's, needs no table rebuild.
- **Training:** `vision labels` exports merged regions in the eval format, marked
  `reviewed: false`. Once corrected they are the labelled set SC-14 has been waiting for,
  and data for a learned segmenter.

### Reconciling sightings (decided 2026-12-14)

The first full run (11 photos, 740 staged) had four reshoot pairs 7.5 hours apart, books that
moved between bookcases, and one real second copy (*Speedboat*, NYRB and W&N). A first design
compared photos with photos: register a new photo against earlier ones by homography and match
books inside the overlap. It was dropped. Duplication is about copies, not photos. A moved
book, a new angle, a close-up against a wide shot (48 inliers on the red pair) or a changed
shelf all break the overlap. Mapping regions through the homography was unreliable on the
black pair (3 agree, 2 disagree, 3 missed out of 8).

Decisions by the owner:
- **Compare each sighting with the catalogue**, by the book's identity, at any place and age:
  held copies and older open items. Photos are only evidence.
- **Same work at the same place is the same copy**, linked without a question and counted.
- **Moves** were left to a recommendation that can be switched later. Recommended and built:
  `reconcile.moved = "ask"`, confirmed for a whole photo with one yes (`stage confirm`).
  - A wrong move silently merges two copies.
  - Moves are rarer than reshoots, so this costs about one question per photo.
  - The cases that would give false moves are not measured yet: neighbouring bookcases at a
    photo's edge, and two copies of one edition.

  Switching is a config change: every link stores its evidence and the policy in force, and
  `stage recheck` re-applies the policy to open items. Flip `moved` to `auto` once runs show
  no wrong moves among the confirmed ones.
- **Audit folds in.** No `shelf-audit` skill and no `audit` commands. A reshoot is an audit of
  what it shows, so the shelf-photo skill will report found, added, moved and not seen. The
  report is planned (M7).
- **No whole-photo registration.** It isn't core: locations and areas say where a photo is,
  and shelf order will give coverage. Spine-crop matching stays planned, only for the few
  uncertain pairs (a gap between linked neighbours, a tie). A match is evidence of the same
  copy. No match is not evidence of a different one, because lighting and angle defeat it.

How it was built:
- **Second-copy evidence:** both in one photo, another ISBN, publisher marks that differ
  (neither contains the other), or different numbers in the titles read (Granta 161 and
  Granta 191 can share one Open Library work).
- **Identity without a provider match:** the same title and author surname read, so that two
  sightings of a book no provider knows are asked about once.
- **A sighting of an open item becomes `linked`** (migration 0009 adds the status). It is
  settled and is not a question. It follows the item: accepted onto its copy, or rejected with
  it. Links go only to *older* items, so the first sighting is the one asked about, and a
  chain ends at it.
- **The migration rebuilds `ingest_items`**, which `photo_regions` refers to. SQLite counts the
  rows dropped with the old table as foreign key violations even when deferred, so such a
  migration starts with `-- rebuild`. `db.migrate` then runs it with foreign keys off (outside
  a transaction, as SQLite requires) and runs `foreign_key_check` before committing.
- **`stage unlink`** stages the item again on its own, and records the copy or item in
  `not_same` so that it is never linked to that one again. Unlinking from a held copy unlinks
  the photo's region, puts `last_seen` back to the latest photo still linked to it, and
  places the copy again.
- **Not built yet:** shelf order and coverage, spine-crop matching, the edge-of-photo rule,
  timeline contradictions (seen at A, then B, then A again), and the report.
- **Not measured yet.** The pre-reset copy of the 11-photo run is no longer on disk, so the
  replay evaluation needs a fresh read of the photos.

### Privacy screen (issue #9, 2026-12-17)

Shelf photos show framed family photos, letters and cards. The owner asked for a first pass
that blacks these out before anything is read, done by a Sonnet agent on a low-resolution
copy, covering only the item and irreversibly.

- **Its own task, before everything.** `redact_photo` runs before tiling, OCR or any crop,
  so no tile reader, reviewer or API model ever sees the unscreened photo. Folding it into
  `read_tile` would have been cheaper but too late: the tiles would already show the items.
- **Low resolution, then close-ups.** Finding uses a 768 px preview with a ruler in
  full-photo pixels (about 0.8k image tokens; a tile is about 4.8k): frames and cards are
  large and easy to see. The first trial (1024 px, outlines straight from the preview, 20 px
  margin) found every frame but its boxes were loose, and it took a book's cover picture for
  a photo. So found items get close-ups, where a second pass fixes the edges and can drop
  false positives. Close-ups cost tokens only for photos that have personal items.
- **Second trial** (768 px with close-ups, same 11 photos): edges follow the frames, tilted
  ones included, with less shelf covered; the close-ups dropped four false positives (a
  book cover, a dust jacket, two shop prints) and a price tag. One standing greeting card
  was missed, read as a book. Accepted (owner): an occasional missed minor item is better
  than covering books.
- **Margin.** With edges from close-ups, outlines grow by 0.25% of the long side (10 px).
- **Cards, awards and certificates** are always covered (owner, 2026-12-17): shop-bought
  cards are often signed inside.
- **Default on** (`vision.redact.mode = "llm"`). Photos prepared earlier are screened with
  `vision redact`, which redraws their images in place rather than reading the books again
  (owner, 2026-12-17: fix the existing photos without rescanning).
- **Batching.** One subagent screens up to 6 previews: starting a subagent costs more than a
  preview.
- **Not built:** adding an outline by hand after the screen (a missed item).

## M3: publish

- **Nested snapshot.** Works carry their authors, editions, publishers and
  series inline (with `match_key`s), as the spec says; no top-level entity lists.
- **Fail closed everywhere.** A table missing from the policy defaults to
  private; only allow-listed columns are ever selected; `id` is always included
  (merging needs it).
- **Match keys never use private data.** `title_author` is built from the first
  author only if that author is public (otherwise omitted); a publisher's key
  collapses to its parent only if the parent is public.
- **`copy_count`** counts held copies (present or missing), excluding copies
  with an explicit `private` override. Copies are private by default, so the
  count is an aggregate the policy opts into (`public.copy_count`).
  **question:** is that the intended reading?
- **`show_site`** publishes only the top-level location name, and only if that
  site has no explicit private override.
- **Manual merge keys** (`link`/`unlink`) are M8; the schema reserves
  `match_keys.manual` and the merger already honours it.
- **Reference merger** (`bookshop_bandit_core.merge`): the spec's rules as code, for
  tests and the viewer. Fuzzy matches never join two works from the same
  instance or works with different `ol_work_key`s. Editions with the same
  ISBN from several sources become one edition with per-source holdings.
- **`instance fork`** uses SQLite's backup API (consistent with WAL).

## M5: feeds and notifications

- **Replies resolve staged items.** SC-15 says feed input only creates staged
  items or LLM tasks, but SC-19 has people answer report questions by email.
  Implemented: a reply from a verified sender, threaded to one of our reports,
  can resolve (accept, reject, pick, set location/ISBN) only the staged items
  that report asked about. It cannot create, edit or remove catalogue records.
  Corrections to already-accepted records by email are not supported yet.
  **question:** is that the intended boundary?
- **Auto-accept applies to feed input too.** An ISBN line from a verified sender
  with a known location is accepted by the normal rule; it still passes
  through staging (`ingest_items`), so every copy traces to its message.
  Set `[ingest] auto_accept = false` to stage everything.
- **Exactly-once**: a receipt is written before any work; each derived item has
  a stable `source_ref` (`feed:message#isbnN`, `#attN.K`, `#jsonN.K`) and is
  skipped if present; tasks use dedupe keys; photos de-duplicate by SHA-256;
  ack only after commit. A crash mid-message resumes on the next run. Three
  failed runs quarantine the message.
- **Unrouted mail** (plus-address for another slug, or no route with
  `require_route = true`) is recorded, listed in reports and left in place.
- **Held mail reasons are rechecked** (decided 2026-12-13). The reason was worked
  out once, on arrival, so it was still wrong after the owner allowed the sender.
  Once the feed's config changes, `feeds process` checks quarantined messages
  again and stores the reason with `would_pass`. It never releases one. A fingerprint
  of the config is stored with the checks, so mail is downloaded again only after a
  change. The alternatives were a read-only `feeds release --check`, which costs a
  call for each message, or only labelling the reason with its date.
- **Held mail can be dismissed** (decided 2026-12-13). It used to be listed on
  every run and in every report. `feeds dismiss` hides it from both, and the
  message itself is not touched. There is no GUI control yet, because the GUI does
  not list held mail.
- **Sender verification (JMAP)**: DMARC `pass` in Authentication-Results, plus
  the sender allow-list and plus-address token when configured.
- **Report cadence**: a report is sent only when something changed since the
  last one on that channel (new acceptances, errors, or a different set of
  questions), so weekly runs don't repeat identical mail. "Since the last
  report" is measured by event-log position, not wall-clock time.
- **Machine messages**: a JSON attachment `{"schema": "bookshop-bandit.stage-add/1",
  "data": {…}}` is staged directly. Transfers (`bookshop-bandit.transfer/1`) are M8.
- **Notifiers**: `jmap` and a `file` notifier (writes reports to a folder; handy
  for local runs or a Syncthing folder).
- **`bookshop-bandit run`** also writes the JSON backup when `backup.export_path` is
  set; committing it to git is left to the operator.
- **Extra commands**: `reports preview`, `reports list`, `stage retry`,
  `tasks show`, `instance rename`, `tags value add`.

## M6: desktop editor

- **Audit screen**: listed under "Editor GUI" but also under M7, and it needs the
  `audit` commands. Left for M7.
- **Publish preview only previews.** The spec names the screen for what the next
  snapshot changes; pushing stays a deliberate `bookshop-bandit publish`.
- **`s` skip is not the answer "skip".** In the GUI `s` leaves an item staged
  (the spec lists a separate `r` reject); the short answer "skip" in a report
  reply or `stage resolve --answer` still rejects. **question:** should the
  answer "skip" also just leave the item?
- **Reject asks for confirmation**, because nothing can reopen a rejected item.
- **Polling compares the event log's append position**, not the highest event ID:
  IDs are ordered only within one process, so another process's event could sort
  below one already seen.
- **Publisher parent (imprint) is not editable** in the form: the field holds an
  internal ID, which people never type (SC-19). Use
  `publishers edit ID parent_id=…`.
- **PySide6-Essentials** is the dependency: the same `PySide6` modules without
  the large add-ons.
- **New read commands** so agents see what the screens show: `photos list`,
  `photos show`, `locations show`. Staged items now carry `photo` (crop and
  overview paths), and a partial `stage resolve` returns `needs_codes`.
- **Core fixes found on the way** (they affect the CLI too): a failed network
  lookup in `stage resolve --isbn` no longer discards the item's candidates;
  `--manual` keeps a scanned ISBN that no provider knows; `--set field=` clears a
  field; clearing a required field, reusing another record's unique value or a
  non-numeric year is a usage error rather than a crash; a location cannot be
  renamed to nothing or to a sibling's name.
- **Location areas** (issue 6, 2026-12-14). Choices the issue left open: a book is
  placed by the centre of its outline; overlapping areas go to the smallest; "latest"
  is the photo's time, not when the area was drawn; a location a person gave after the
  photo outranks it, so drawing on an old photo never undoes a later `move`. Latest
  can only apply to a copy seen in two photos, and nothing linked those before, so
  `stage resolve --same-copy` was added. It is the manual half of the reshoot design;
  automatic matching is not built. A report reply cannot use it, because it moves a
  catalogued copy (SC-15).
- **Managed by ISBN** (GitHub issue 3, 2026-12-14). A work or edition with an ISBN,
  its own or its work's (the same test as the barcode icon), is *managed*: `edit`
  refuses it without `--unlock`, and the GUI greys its fields until *Edit by
  hand…*. Unlocking sets `manual` on the row. So does any edit by hand, so that an
  ISBN typed into a book kept by hand does not lock it. A work is unlocked apart
  from its editions. The GUI button unlocks the book shown, that is its work and
  that edition. Copies, authors, publishers and series are never managed. Nothing
  refreshes a managed record from the providers yet. The flag says only whose
  details they are. A hand-kept work is not filled in when another edition of it
  is added.
- **Catalogue shows a whole book** (issue 2). The list is works only. The right side
  holds the work, one edition and one copy, each with a switch when there are
  several, and one *Save* for all of them. A copy's shelf photos (issue 1) show in
  its part, because a photo records the book at one location. Selecting several
  works moves or removes all their held copies. A work or edition with no copies
  left is deleted with `remove` in the CLI: the GUI no longer offers it.
