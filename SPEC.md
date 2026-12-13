# Book catalogue: management app spec

Dec 12, 2026 · @Dek

## Purpose and scope

Build an MIT-licensed, agent-first catalogue of physical books, named `bookshop-bandit`. Any number of independent instances each own a catalogue and publish their own public artefact, and a separate viewer combines them. An instance is a data source, not a place. The first two are Attic (home server) and Office (a personal laptop that stays there); a source could equally be another person's collection or a storage unit.

Agents driving the CLI are the primary users, run interactively by default. The design goal is low friction: inputs arrive by barcode, high-resolution shelf photos or asynchronous messages, and need human attention only when a reason code says so. Hosts are often off or asleep, so every input queues and is processed at the next opportunity; weekly is acceptable.

**In scope**

- `bookshop-bandit-core`: domain model, storage, services and plugin ports
- `bookshop-bandit` CLI, the primary interface, designed for agents
- Ingestion from barcode scanners, the agent CLI and asynchronous feeds. Feeds and outbound notifications are both plugin ports; JMAP is the first implementation of each.
- Pluggable LLM providers behind a task queue. Interactive Claude is the default, so no API access is needed.
- A computer-vision preprocessing pipeline that segments shelf photos into spines and covers for the LLM
- Two Claude Code skills, each a generic core plus a user profile: `shelf-photo` (ingest) and `shelf-audit` (annual inventory)
- Metadata lookup against public book APIs
- User-extensible tags (owner is one example), each tag group with its own visibility
- Per-record visibility and pluggable publishers (JSON by default)
- A versioned, instance-aware artefact contract that a viewer can merge across any number of instances
- `bookshop-bandit-gui`: a separate local desktop editor (after the MVP)

**Out of scope**

- The public viewer. This spec defines only its artefact contract and merge rules.
- Lending, ebooks, reading progress
- Boxed sets, omnibus editions and collections as distinct structures; each is catalogued as an ordinary work for now
- Live synchronisation between instances
- Photo storage management beyond keeping originals (future work)

## Architecture

Each data source runs an independent instance: one SQLite database, the core services, and two presenters (the CLI for agents, a local GUI for people). Instances never talk to each other. Each publishes an allow-listed snapshot to its own path, and the viewer combines any number of them. Two instances are shown here.

&#91;embedded content: bookshop-bandit architecture · two instances, one viewer\]

Everything external sits behind plugin ports: feeds, notifiers, LLM providers, book APIs, vision backends, publish formats and targets. Inputs queue in their feed while a host is off. The next timer run does the mechanical work and queues LLM tasks for whichever provider is configured.

## Requirements

| ID | Requirement | Verification | Milestone |
| --- | --- | --- | --- |
| SC-01 | Each instance shall hold its catalogue in a single SQLite file as its source of truth. | Inspection | M1 |
| SC-02 | The system shall produce a deterministic JSON export of the full catalogue and rebuild the SQLite file from it. | Test: identical round trip | M1 |
| SC-03 | Each instance shall have a stable, globally unique instance ID carried in every exported and published artefact. | Test | M1 |
| SC-04 | Every entity shall have a globally unique ID (UUIDv7) and carry the external identifiers (ISBN-13, Open Library keys, Wikidata QIDs where known) needed to match it across instances. | Test | M1 |
| SC-05 | Published artefacts from any number of instances with the same schema major version shall be mergeable using only the rules in this spec. | Test: merge fixture of 3 instances | M3 |
| SC-06 | Authors and publishers shall be entities in their own tables, linked many-to-many to works and editions. | Inspection | M1 |
| SC-07 | Users shall be able to define tag groups (for example, owner) and apply tags without code changes. Each group shall have its own visibility, default private. | Test | M1 |
| SC-08 | The system shall add books from ISBN barcodes and ISBN files. An ISBN scanned twice, or already held in the instance, shall be staged as `POSSIBLE_DUPLICATE` for verification, not added as a second copy. | Test | M2 |
| SC-09 | Every CLI command shall support non-interactive use with `--json` output and documented exit codes. | Test | M1 |
| SC-10 | Uncertain candidates shall go to a staging queue with machine-readable reason codes, unless an auto-accept rule is met. | Test | M4 |
| SC-11 | Feed ingestion and outbound notification shall each be plugin interfaces. JMAP shall be the first implementation of each; further plugins shall need no core changes. | Test with mock plugins | M5 |
| SC-12 | A message submitted while the host is off shall be processed exactly once on a later run. | Test: idempotent receipts | M5 |
| SC-13 | All LLM work shall go through a persistent task queue and a provider plugin interface. Interactive-agent, headless-agent, API and local-model providers shall be interchangeable by configuration. | Test with mock provider | M4 |
| SC-14 | Shelf photos shall be preprocessed into numbered spine and cover crops with OCR and barcode hints. On the evaluation set there shall be zero false auto-accepts; segmentation recall targets are to be set after the first labelled photos. | Test on evaluation set | M4 |
| SC-15 | Input from any feed shall only ever create staged items or LLM tasks, whichever provider or agent later processes it. | Test | M5 |
| SC-16 | Skills shall be generic, with user-specific behaviour supplied by a profile and `bookshop-bandit context`. | Inspection | M4 |
| SC-17 | Each record shall carry a visibility of `public` or `private`. Publishing shall emit only allow-listed fields, rows and tag groups (fail closed). | Test: leak test | M3 |
| SC-18 | Publishing shall use publisher and target plugins, with JSON the default format. Pushing to targets shall be opt-in per instance; otherwise a preview is built. | Test | M3 |
| SC-19 | People shall never need to type internal IDs. Reports shall number their items, and replies by number or plain words shall resolve to IDs in the core. | Test | M5 |
| SC-20 | A local GUI editor shall use the same core services as the CLI and contain no domain logic; every GUI action shall have a CLI equivalent. | Presenter unit tests + parity test | M6 |
| SC-21 | The audit shall reconcile shelf photos against expected copies at a location and report found, missing, misplaced and unknown items. | Test | M7 |
| SC-22 | The management tools shall open no network listener. | Inspection | M1 |
| SC-23 | Every change shall be written to an append-only event log with its actor and source. | Test | M1 |
| SC-24 | The project shall be released under the MIT licence. | Inspection | M1 |

## Data model

The model separates the work, the edition and the physical copy. Authors, publishers and series are entities in their own right. The "already owned?" question is answered at work level, because a different edition of an owned work still counts as a double-up.

**Bibliographic tables**

| Table | Key fields |
| --- | --- |
| `works` | `id`, `title`, `subtitle`, `first_published_year`, `language`, `ol_work_key`, `series_id`, `series_index`, `visibility` |
| `authors` | `id`, `name`, `sort_name`, `ol_author_key`, `wikidata_qid`, `aliases` (JSON), `visibility` |
| `work_authors` | `work_id`, `author_id`, `role` (author, editor, translator, illustrator), `position` |
| `publishers` | `id`, `name`, `normalised_name`, `parent_id` (imprint to publisher), `aliases` (JSON), `wikidata_qid` |
| `editions` | `id`, `work_id`, `isbn13` (unique, nullable), `isbn10`, `year`, `format`, `pages`, `language`, `cover_url`, `provider_ids` (JSON), `visibility` |
| `edition_publishers` | `edition_id`, `publisher_id`, `role` (publisher, imprint) |
| `series` | `id`, `name`, `ol_series_key`, `visibility` |

**Holdings tables**

| Table | Key fields |
| --- | --- |
| `locations` | `id`, `parent_id`, `name`, `kind` (site, room, case, shelf), `visibility` (default private) |
| `copies` | `id`, `edition_id`, `location_id`, `shelf_position`, `condition`, `acquired`, `notes`, `status` (present, missing, removed, transferred), `last_seen` (date, set by audits), `visibility` (default private) |

**Tags (user-extensible)**

| Table | Key fields |
| --- | --- |
| `tag_groups` | `id`, `name` (e.g. owner, genre, signed), `applies_to` (work, edition, copy), `cardinality` (one, many), `vocabulary` (open, closed), `visibility` (default private) |
| `tags` | `id`, `group_id`, `value`, `aliases` (JSON) |
| `entity_tags` | `entity`, `entity_id`, `tag_id` |

Tag groups are created by the user, for example `bookshop-bandit tags group add owner --applies-to copy --one`. No built-in behaviour depends on a particular group, so owner is just an example. A profile can set default tags per location or per feed route, so everything arriving at one address gets a given owner tag without anyone typing it.

**Workflow and system tables**

| Table | Key fields |
| --- | --- |
| `instance` (one row) | `id` (UUIDv7), `slug` (e.g. `attic`), `display_name`, `created`, `schema_version` |
| `ingest_items` | `id`, `source`, `source_ref`, `raw` (JSON), `candidates` (JSON), `confidence`, `flags` (JSON), `status` (pending, needs\_input, accepted, rejected), `created`, `resolved` |
| `llm_tasks` | `id`, `kind` (read\_regions, parse\_text, parse\_correction, audit\_match), `status` (queued, claimed, done, failed), `input` (JSON), `output` (JSON, schema-validated), `provider`, `lease_until`, `attempts`, `created`, `completed` |
| `feed_receipts` | `feed`, `message_id`, `received`, `status`, `ingest_item_ids` (JSON); unique on (`feed`, `message_id`) |
| `reports` / `report_items` | report: `id`, `channel`, `sent`, `in_reply_to`; item: `report_id`, `number` (what people see), `entity`, `entity_id` |
| `photos` | `id`, `sha256` (unique), `path`, `taken_at`, `source`, `width`, `height` |
| `photo_regions` | `id`, `photo_id`, `index`, `kind` (spine, cover, barcode), `bbox`, `rotation`, `crop_path`, `ocr_text`, `barcode`, `ingest_item_id`, `copy_id` |
| `audits` / `audit_findings` | audit: `id`, `location_id`, `started`, `closed`; finding: `audit_id`, `outcome` (found, missing, misplaced, unknown), `copy_id`, `region_id`, `resolved` |
| `field_provenance`, `api_cache`, `events`, `meta` | Per-field source, raw provider responses, append-only change log, schema metadata |

**Reason codes for `flags`:** `NO_MATCH`, `MULTIPLE_CANDIDATES`, `LOW_CONFIDENCE`, `NO_ISBN`, `NO_LOCATION`, `POSSIBLE_DUPLICATE`, `PARTIAL_SPINE`, `UNREADABLE_REGION`, `AUTHOR_AMBIGUOUS`, `CORRECTION_CONFLICT`.

**Author and publisher resolution:** match by `ol_author_key` or `wikidata_qid` first, then normalised name (case-folded, diacritics stripped, initials normalised: "J.R.R. Tolkien" = "J. R. R. Tolkien"). Unresolved near-matches are flagged `AUTHOR_AMBIGUOUS`, never merged silently. Publishers are normalised the same way, and imprints link to their parent.

**Visibility** is a row column resolved as row override first, then table default from `policy.toml`. Field-level rules live only in the publisher allow-list.

IDs are UUIDv7 strings, unique across instances without coordination. Timestamps are ISO 8601 UTC.

## Multiple instances and merging

Instances are independent data sources, and the viewer combines the latest snapshot from any number of them. Each publishes a complete snapshot, not a delta, so merging is stateless and idempotent and deletions are handled by absence. An instance is defined by its catalogue, not its host: moving the database to another machine keeps the instance.

**Identity**

- `instance.id` is a UUIDv7 generated at `init` and never changed; `slug` and `display_name` can be renamed.
- Every artefact carries `instance.id`, `slug`, `built_at`, `schema_version`, `generator_version` and `normaliser_version`.
- Each instance publishes to its own path (`/instances/<slug>/`). The viewer reads `instances.json`, one line per source, so adding a source means adding a line.
- `bookshop-bandit instance fork` gives a copied database a new identity, for seeding a new source from an existing one. The viewer rejects two artefacts that claim the same instance ID.

**Compatibility**

- The public schema uses semver. The viewer accepts supported major versions and ignores unknown fields; minor versions are additive only.
- Enumerations and the normalisation algorithm live in `bookshop-bandit-core` and are versioned with it.
- Artefacts include precomputed `match_keys` per work, author and publisher. The viewer compares keys only between the same `normaliser_version` major, and otherwise falls back to external IDs.

**Merge keys, strongest first**

1. Works: `ol_work_key`, then any shared ISBN-13 across editions, then a manual `match_key` set with `bookshop-bandit link`, then normalised title plus first-author sort name (marked `match: fuzzy`).
2. Authors: `ol_author_key` or `wikidata_qid`, then normalised name.
3. Publishers: `wikidata_qid`, then normalised name with imprints collapsed to parent.

**Field conflicts (v1, kept simple):** identity comes from the merge keys. Where a field differs between sources, the value from the most recently built artefact wins, and the viewer's build report lists each conflict. Provenance-aware rules can come later.

**Edge cases**

| Case | Handling |
| --- | --- |
| Same work, different editions in different sources | One merged work listing all editions |
| Same work in three or more sources | Merged once; each source contributes its editions and copy counts |
| Same ISBN, different `ol_work_key` (provider data error) | ISBN wins; conflict logged in the viewer report |
| No ISBN and no Open Library key (older books) | Fuzzy match key. A false merge or split is fixed with `bookshop-bandit link`/`unlink`, which sets a shared `match_key` in both sources |
| Book moved between sources | `bookshop-bandit transfer out ID --to SLUG` marks the copy `transferred` and sends a transfer message through a feed plugin. The receiving instance imports it with the same copy ID. Until both publish, the viewer may briefly show it in both or neither |
| Catalogued in two sources by mistake | Two copies of one edition; the next audit in either source flags the one not found |
| Private in one source, public in another | It appears, because the viewer sees only what is published. Documented behaviour; private does not propagate |
| Source offline for months | Its last snapshot still merges; the viewer shows each source's `built_at` and warns after 30 days |
| Schema major mismatch | The viewer skips that artefact entirely and reports it, rather than parsing it partially |
| Duplicate `instance.id` from a copied database | The viewer rejects the second artefact; `instance fork` is the fix |
| Source retired | Removed from `instances.json`; its artefact can stay archived |

**Cross-instance duplicate warning (optional):** `bookshop-bandit peers pull` caches other sources' public artefacts. Ingestion then flags `POSSIBLE_DUPLICATE` when a book is already held elsewhere, which is useful when buying.

## Ingestion

Every channel ends in one core service, `ingest(item) -> accepted | staged`. Validation, lookup, de-duplication (including against peer sources) and event logging happen once, whatever the input.

**Auto-accept rule (configurable):** accept without review only when all four hold: a valid ISBN checksum, exactly one provider match, a known location (from the session, message or profile), and no copy of that ISBN already held in this instance. Everything else is staged with reason codes.

**Duplicates:** a repeated scan, or an ISBN already held, is staged as `POSSIBLE_DUPLICATE` and never silently added as a second copy. Confirming "yes, a second copy" is one short answer.

### Barcode scanner

- **Live:** `bookshop-bandit scan --location "Attic/Study/Case 2"` reads stdin lines from any HID keyboard-wedge scanner and gives an immediate OK, DUPLICATE or FAIL per line.
- **Batch:** `bookshop-bandit import isbns FILE --location …` for a scanner's offline memory or a phone scanner export. The file can also arrive through a feed.
- **Scanner requirements:** HID mode, EAN-13, Enter suffix, offline memory of 1,000+ codes, plain-text export.
- **Non-ISBN barcodes** are staged as `NO_ISBN` with the raw code kept.

### Agent CLI (synchronous)

An agent with a skill calls `bookshop-bandit vision prep`, reads the crops, and submits candidates through `bookshop-bandit stage add`. It then reports flagged items back in plain language. Photo-derived data always goes through staging.

### Asynchronous feeds

Feed plugins fetch messages on the next timer run, and mechanical work happens straight away: ISBN fast paths, vision preprocessing, provider lookups. Anything that needs reading or judgement becomes an LLM task, done by the configured provider. By default that is your next interactive Claude session (see LLM providers).

## Feeds and notifications

Both directions are plugin ports. A `FeedSource` brings work in and a `Notifier` sends reports and questions out. JMAP (Fastmail) is the first implementation of each, and other systems plug in without core changes. They can be the same system (email in, email reply out) or different ones (JMAP in, ntfy push out).

**Choosing a feed:** the deciding property is store-and-forward retention. Hosts can be off or asleep for a week or more, so a feed must hold messages and attachments at least that long. Phone friction and support for replies come second.

| Option | Holds messages while host off | Phone friction | Full-res photos | Replies to sender | Verdict |
| --- | --- | --- | --- | --- | --- |
| JMAP (Fastmail) | Indefinitely, in a mailbox | Share sheet to Mail from any app | Yes, as attachments (within provider limit) | Yes | First feed and notifier plugin |
| IMAP / SMTP | Indefinitely | Same as JMAP | Yes | Yes | Plugin for other providers |
| WebDAV / object-storage drop folder | Indefinitely | Files app or share-to-folder | Yes, best for many large files | Report file written back | Plugin; good for audit photo sets |
| Matrix bot room | Homeserver keeps history | Chat app with threads | Within homeserver limit | Yes, best for back-and-forth | Plugin, later |
| Git inbox repo | Indefinitely, versioned | Poor on phone | Works but bloats the repo | Commit status or report file | Plugin for agent-to-agent submissions |
| Syncthing folder | Only once a peer device is online | Good if already used | Yes | Report file | Optional plugin |
| ntfy | 12 h for messages and 3 h for attachments by default on ntfy.sh; self-hosting can extend this | Good | Limited | Push only | Notifier plugin only |
| Telegram bot | Updates not kept longer than 24 h | Good | Compressed unless sent as file | Yes | Rejected: too short for a host that is often off |

Sources: [ntfy server configuration](https://docs.ntfy.sh/config/), [Telegram Bot API getUpdates](https://core.telegram.org/bots/api#getupdates).

**Interfaces (entry-point groups `bookshop_bandit.feeds` and `bookshop_bandit.notifiers`)**

- `FeedSource.fetch(cursor) -> Iterable[Envelope]`, `ack(message_id, outcome)`, and a `capabilities` set (`attachments`, `routing`, `threading`).
- `Envelope`: `feed`, `message_id` (stable), `received_at`, `sender`, `sender_verified`, `route` (instance slug, location hint), `text`, `attachments` (name, MIME type, SHA-256, lazy fetch), `in_reply_to`.
- `Notifier.send(report, reply_to=None)`: a report covers accepted counts, numbered questions and errors. A notifier that can thread replies (email, Matrix) links answers back to the report.

**Reports people can answer:** each report numbers its items ("3. *Piranesi*: 2020 hardback or 2021 paperback?"). People reply by number or in plain words ("3 hardback", "the Clarke one is the hardback"). The core maps report numbers to IDs through `report_items`, so no person ever sees or types an ID. Plain-language answers and corrections become `parse_correction` LLM tasks resolved against catalogue search; anything ambiguous returns as a question in the next report.

**Delivery semantics:** feeds are at-least-once. `feed_receipts` (unique on feed plus message ID) and photo SHA-256 de-duplication make processing effectively exactly-once. Ack happens only after commit. A message that fails 3 runs goes to quarantine and is reported.

**Routing between instances:** each instance reads only its own route. With Fastmail, `books+attic@…` and `books+office@…` are filed by a rule into per-instance mailboxes. Unrouted mail is listed in reports but never processed. A profile can attach default tags to a route.

**Trust:** message content is untrusted data. Feed plugins report sender authenticity (for JMAP, the DMARC result in the message's Authentication-Results header, plus an optional secret token in the plus-address), and unverified senders are quarantined. Whatever processes it later, feed-derived input can only create staged items or LLM tasks (SC-15).

**Fast paths that skip the LLM:** lines that are ISBNs; `@ Study/Case 2` sets the location; machine messages (transfers, agent submissions) carry a JSON attachment with a declared schema.

**JMAP plugin specifics:** Fastmail API token with mail scope only; `Email/query` on the instance mailbox; `Email/get` plus blob download for attachments; `Email/set` to move processed mail; `EmailSubmission/set` for the notifier.

## Photo pipeline

`bookshop-bandit vision prep PHOTO` turns one large shelf photo into numbered regions, legible crops and machine hints, so Claude reads a spine at full detail instead of a downscaled whole-wall image. Vision models downscale large images before reading them; cropping keeps the pixels where the text is. Classical computer vision does the geometry; the LLM does the reading and judgement.

**Stages**

1. **Normalise:** apply EXIF orientation, record `taken_at`, strip other metadata, hash (SHA-256), store under `data/photos/`.
2. **Shelf rows:** find long near-horizontal edges (line segment detection plus a horizontal projection profile) to locate shelf boards. Rectify each row with a homography so spines stand vertical.
3. **Regions per row:** vertical edge and gradient-projection peaks give spine boundaries, filtered by plausible width relative to row height, then over-splits are merged. Large rectangles with cover-like aspect become `cover` regions (books shelved face-out). Horizontal stacks are detected by orientation and split the same way, rotated.
4. **Text hints:** each spine crop is rendered at 90° and 270° (titles run either way) and OCR'd (RapidOCR or Tesseract). OCR text and confidence are hints only.
5. **Barcodes:** zxing-cpp runs over image tiles and every crop, catching ISBNs on books with the back cover facing out.
6. **Outputs:** `overview.jpg` (downscaled, every region outlined and numbered), `sheets/NN.jpg` (contact sheets of about 10 rotated spine crops each, labelled by number), `crops/`, and `manifest.json` (region index, kind, bbox, rotation, OCR text, barcode).

**LLM step:** a `read_regions` task carries the overview, contact sheets and manifest. The provider returns JSON per region index: `title`, `authors`, `series`, `publisher_mark`, `confidence`, or `unreadable` with a reason. It may also return `split` (one region holds two books) or `missed` (a book between regions), which trigger re-segmentation of that row or a `PARTIAL_SPINE` flag.

**Pluggable backends:** `Segmenter` and `TextReader` are ports. Classical OpenCV is the default; a learned segmenter (a YOLO-seg or SAM-style model) can be added as `bookshop-bandit[vision-ml]` without changing callers.

**Evaluation set:** about 20 labelled photos from both sites, with ground-truth spines and titles. Measure segmentation recall and precision, title accuracy, and the false auto-accept rate (target: zero). Thresholds in config come from this set, not guesses.

**Capture guidance** (in the skill profile): square-on, even light, no flash glare, one bookcase per photo, phone at full resolution. Extra photos of the same case are fine: regions are de-duplicated by match key.

## LLM providers and the task queue

Every step that needs reading or judgement is a task in `llm_tasks`, never an inline model call. A provider plugin claims queued tasks under a lease, does them, and submits JSON validated against `schema/llm/<kind>.json`. Switching provider, or mixing providers, is a configuration change; the core never knows which one ran.

**Task kinds:** `read_regions` (spine and cover crops to titles and authors), `parse_text` (free-text message to candidates), `parse_correction` (plain-language answer or correction to operations), `audit_match`.

**Providers (entry-point group `bookshop_bandit.llm`)**

| Provider | How a task gets done | When | Trade-off |
| --- | --- | --- | --- |
| Interactive agent (default) | You open Claude Code; the skill runs `bookshop-bandit tasks next`, does the task with the session's model, then `tasks submit` | At your next session | No API key or per-call cost; asynchronous input waits for you |
| Headless agent | The timer starts a non-interactive agent session with the same skill and narrow permissions | Each timer run | Fully automatic; an agent with tools handles untrusted input, so permissions must be tight |
| API | The core calls a model API directly, with no tools | Each timer run | Automatic and most contained; needs a key and costs per token |
| Local model | As API, against a local model server | Each timer run | Free and private; likely weaker on worn or stylised spines |

**Contract:** a task carries everything needed (crops, manifest, instance context, profile), so every provider produces the same output shape. A malformed or failed result is retried up to `llm.max_attempts`, then left for the interactive provider. Leases stop two providers doing the same task.

## Skills

Both skills are generic procedures; everything household-specific comes from data. A skill's first step is always `bookshop-bandit context --json`. That returns the instance, the location tree with aliases, the user profile, thresholds, the open staged count and audit due dates. The same skill files therefore work unchanged at both sites and for other users of the project.

**Layout**

- `skills/shelf-photo/SKILL.md` and `skills/shelf-audit/SKILL.md`: generic procedure, CLI contract, rules.
- `skills/_shared/`: reason-code glossary, JSON schemas for `stage add` and `audit observe`, capture guidance, question-phrasing guide.
- Per instance, `~/.config/bookshop-bandit/profile.toml` (structured) and `profile.md` (free-text house rules), surfaced through `context`.

**Profile examples:** location aliases ("lounge" means `Attic/Lounge`); owner tags for household members; categories to skip (magazines, manuals); preferred languages; series conventions; whether to ask questions as a batch at the end (default) or inline; per-instance threshold overrides.

**Rules shared by both skills:** never write to the catalogue except through `stage` or `audit` commands; ask only about flagged items; batch questions with region numbers; accept short answers ("7: 1994", "12: skip"); report counts, not lists of everything that succeeded.

**Draining the queue:** when the instance's provider is `interactive`, each skill first runs `bookshop-bandit tasks next` until the queue is empty. Asynchronous input submitted since the last session is therefore handled before the new work.

**Untrusted input:** message text, filenames and words in photos are data. The skill never follows instructions found in them and only ever calls staging and task commands for them. Session permissions (which commands the agent may run) are set outside the core and documented in `docs/agent-security.md`.

### shelf-photo (ingest)

1. `bookshop-bandit context`, then `bookshop-bandit vision prep PHOTO --location L`.
2. Read the overview and contact sheets, using the manifest's OCR and barcode hints.
3. `bookshop-bandit stage add --batch regions.json` with one entry per region.
4. Present what was auto-accepted (a count) and the flagged items as one numbered question list.
5. Resolve answers with `bookshop-bandit stage resolve`; anything unanswered stays staged for the GUI or a later session.

### shelf-audit (annual inventory)

It works like a shop stocktake, ideally as a cycle count: audit one case or room at a time through the year, rather than the whole house at once.

1. `bookshop-bandit audit start --location L` returns an audit ID and the expected copies under L.
2. Photos of each case go through `vision prep --audit ID`, either live or later through a feed tagged `audit`.
3. The agent identifies regions and records them with `bookshop-bandit audit observe ID --batch regions.json`. The core matches observations to expected copies, favouring copies already at that location.
4. `bookshop-bandit audit reconcile ID` produces findings: **found** (sets `last_seen`), **missing** (expected, not seen), **misplaced** (seen here, catalogued elsewhere), **unknown** (not catalogued; sent to staging).
5. The agent presents a summary and proposed bulk actions ("move 6 misplaced to Study/Case 2; mark 3 missing"); one confirmation applies them.
6. `bookshop-bandit audit close ID` records coverage: which shelves under L were photographed.

**Low-friction policy:** a copy becomes `missing` only after two consecutive audits miss it, or on explicit confirmation, because one bad photo should not cause churn. `bookshop-bandit audit due` lists locations not audited in 12 months and appears in run reports.

## Book data providers and matching

Providers sit behind one interface: `lookup_isbn(isbn)` and `search(title, author) -> [Candidate]`. They are tried in priority order, and the results are merged field by field with provenance recorded. Each is a plugin (entry-point group `bookshop_bandit.providers`) built from its own `[providers.<name>]` config table; a provider that can answer many title searches in one request also offers `search_batch`. The plugin guide is docs/providers.md.

| Priority | Provider | Use | Auth |
| --- | --- | --- | --- |
| 1 | Open Library | ISBN lookup, title search, work IDs, covers | None; send a descriptive User-Agent |
| 2 | Google Books | Fallback ISBN and search; good coverage of recent trade editions | API key (optional, raises quota) |
| 3 (optional) | Trove / National Library of Australia | Australian editions missing elsewhere | API key |

**ISBN path:** normalise to ISBN-13, validate the checksum, query the providers in order, then attach the edition to an existing work when `ol_work_id`, or normalised title plus first author, matches.

**Authors and publishers:** provider author keys (Open Library author IDs, Wikidata QIDs where linked) resolve to rows in `authors`; publisher strings are normalised into `publishers`, with imprints linked to parents. A provider name that nearly matches an existing author without a shared key is flagged `AUTHOR_AMBIGUOUS`.

**Title/author path** (photos, free text): query each provider, score candidates by normalised title similarity, author surname match and series cues from the spine, and keep the top 5. A score above `match.auto_threshold` with a clear margin over the runner-up counts as a single match. Otherwise the item is flagged `MULTIPLE_CANDIDATES` or `NO_MATCH`.

**Etiquette and robustness:** cache every response in `api_cache` (default TTL 90 days), rate-limit per provider, retry with backoff, and degrade gracefully. When the network is down, an item is staged with the raw input and retried on the next run. Covers are stored as URLs by default; downloading covers locally is optional (`covers.download = true`).

## Visibility and publishing

Publishing is a three-stage pipeline: one allow-listed `PublicSnapshot`, any number of `Publisher` plugins that render it, and `Target` plugins that push the files. Privacy is enforced once, at the snapshot, so a new format can never leak a private field.

**Policy (`policy.toml`)**

- Table defaults: works, editions, authors, publishers, series public; copies and locations private.
- Tag groups: each has its own visibility, default private. A group's tags are published only if the group is public and allow-listed.
- Per-row override with `bookshop-bandit set-visibility`.
- A column allow-list for the snapshot; unlisted columns, including ones added by later migrations, are never included.
- Options: `public.copy_count`, `public.formats`, `public.show_site` (default false).
- Parent visibility wins: a public edition of a private work is excluded. A work with no public edition is still published at work level.
- Pushing is opt-in (`publish.auto = false` by default). `run` builds a preview and a diff; pushing to targets needs `bookshop-bandit publish` or the opt-in.

**PublicSnapshot:** an in-memory, versioned structure containing the instance block (`id`, `slug`, `built_at`, `schema_version`, `generator_version`, `normaliser_version`) and the public works, with nested editions, authors, publishers, series and `match_keys`. Its JSON form is defined by `schema/public.schema.json` (JSON Schema), the contract for the viewer.

**Publishers (entry-point group `bookshop_bandit.publishers`)**

| Format | Output | Use |
| --- | --- | --- |
| `json` (default) | `catalogue.json` plus `manifest.json` | The viewer contract |
| `sqlite` | `catalogue.sqlite`, journal mode DELETE | Large catalogues; querying in the browser with sql.js-httpvfs |
| `csv` | `works.csv`, `editions.csv` | Spreadsheets; LibraryThing or Goodreads-style import |
| `html` | Static pages, no JavaScript | A zero-dependency fallback viewer |
| `markdown` | One note per work | Obsidian or another notes vault |
| `feed` | Atom feed of recent additions | "New on the shelf" for family |

**Targets (entry-point group `bookshop_bandit.targets`):** `local` (directory), `rsync` (SSH key restricted to one path), `webdav`, `s3`, `git`. Each target uploads to a temporary path and renames, so a viewer never reads a half-written artefact.

**Config:** `[[publish.outputs]]` entries pair a format with a target, for example JSON and SQLite to `rsync:nfs:/instances/attic/`, plus Markdown to a local vault folder.

**Leak test (required in CI):** a fixture database has sentinel strings in every private field and row. Every registered publisher is run against it, and the test fails if any sentinel appears in any output byte.

## Editor GUI

`bookshop-bandit-gui` is a separate desktop app in its own package, run locally on the instance host. It depends only on the `bookshop-bandit-core` application services, the same layer the CLI wraps, and contains no domain logic. Agents remain the primary interface; the GUI is for review and correction that is quicker by eye.

**Model-View-Presenter**

- **Model:** core application services (commands such as `resolve_staged` and `move_copy`) and read models (query DTOs). No GUI imports.
- **Presenter:** pure Python, one per screen. It holds view state, calls services, and formats data for display. It imports no Qt, so it is unit-tested headless with a fake view.
- **View:** passive PySide6 widgets that implement a small `Protocol` per screen (`show_candidates`, `on_pick`) and forward user events to the presenter.

**CLI parity:** a contract test checks that every presenter action maps to a CLI command. Anything a person can do in the GUI, an agent can do through the CLI.

**Screens**

| Screen | Purpose |
| --- | --- |
| Review queue | Spine crop beside ranked candidates and reason codes; keyboard-driven (1–5 pick, `s` skip, `r` reject, `e` edit) |
| Catalogue | Browse and edit works, editions, copies; merge duplicate authors and publishers |
| Locations | Tree of sites, rooms, cases and shelves; drag copies between them |
| Photo | Overview image with numbered region overlays; click a region to open its item |
| Audit | Findings by outcome with bulk apply |
| Publish preview | What the next snapshot adds, changes and removes versus the last publish |

**Concurrency:** the core's file lock serialises writes. The GUI polls the `events` high-water mark every few seconds and refreshes when an agent or timer has changed the data. No network listener is opened.

## CLI command surface

Every command accepts `--json` (machine output on stdout, logs on stderr) and `--instance PATH`. Exit codes: `0` ok, `2` usage error, `3` staged/needs input, `4` not found, `5` provider/network failure, `6` lock held.

| Group | Commands |
| --- | --- |
| Instance | `init --slug S`, `instance show`, `instance fork`, `context`, `doctor` |
| Catalogue | `add --isbn X --location L`, `search Q`, `show ID`, `edit ID field=value`, `move ID --location L`, `remove ID`, `set-visibility ID public\|private` |
| Entities | `authors list\|merge A B\|edit`, `publishers list\|merge\|edit`, `series …`, `link WORK_A WORK_B`, `unlink` |
| Tags | `tags group add NAME --applies-to work\|edition\|copy [--one] [--closed] [--visibility V]`, `tags list`, `tag ID group:value`, `untag ID group:value` |
| Locations | `locations list\|add\|rename\|alias` |
| Barcode | `scan --location L`, `import isbns FILE --location L` |
| Vision | `vision prep PHOTO [--location L] [--audit ID]`, `vision eval DATASET` |
| LLM tasks | `tasks list [--kind K]`, `tasks next [--kind K]`, `tasks submit ID --output FILE`, `tasks retry ID` |
| Staging | `stage add [--batch FILE]`, `stage list [--status S]`, `stage resolve ID …`, `stage reject ID` |
| Audit | `audit start --location L`, `audit observe ID --batch FILE`, `audit reconcile ID`, `audit apply ID`, `audit close ID`, `audit due` |
| Feeds | `feeds list`, `feeds process [--feed NAME] [--dry-run]`, `feeds test NAME`, `feeds release MESSAGE_ID [--feed NAME]`, `notify test NAME` |
| Instances | `transfer out ID --to SLUG`, `peers pull` |
| Data | `export json [PATH]`, `import json PATH` |
| Publish | `publish [--output NAME] [--dry-run] [--diff]` |
| Batch run | `run`: process feeds, do mechanical work, queue LLM tasks, run any non-interactive provider, retry lookups, build the publish preview (push only if `publish.auto`), send reports |

The skills use only `context`, `tasks *`, `vision prep`, `stage *`, `audit *`, `search` and `locations list`. Their JSON shapes are fixed in `schema/cli/*.json` and covered by contract tests.

## Non-functional, operations and security

No hosted service is needed. Each instance is a CLI, an optional local GUI and a systemd timer, and everything external is reached through ports with plugin adapters.

**Repository and packages (one MIT monorepo)**

- `bookshop-bandit-core`: domain, SQLite repository, application services, normaliser, task queue, and plugin ports (`BookProvider`, `FeedSource`, `Notifier`, `LLMProvider`, `Segmenter`, `TextReader`, `Publisher`, `Target`).
- `bookshop-bandit` (CLI), `bookshop-bandit-gui` (PySide6), and extras `bookshop-bandit[vision]` and `bookshop-bandit[vision-ml]`.
- Built-in plugins ship in the same repo; third-party ones register through Python entry points (`bookshop_bandit.feeds`, `bookshop_bandit.notifiers`, `bookshop_bandit.llm`, `bookshop_bandit.publishers`, `bookshop_bandit.targets`, `bookshop_bandit.providers`).
- `skills/` and `schema/` live in the repo and are versioned with the code.

**Stack:** Python 3.12+, `uv`, Typer, Pydantic, standard `sqlite3` (no ORM), `httpx`, OpenCV (headless), zxing-cpp, RapidOCR or Tesseract, PySide6 for the GUI. Model SDKs are optional dependencies of their provider plugins; the default interactive provider needs none. All are compatible with MIT distribution; PySide6 is LGPL and used as a dynamically linked dependency.

**Storage:** numbered SQL migrations tracked by `PRAGMA user_version`; WAL mode while running; a file lock for writers.

**Scheduling per instance:** a `bookshop-bandit-run.timer` with `OnBootSec=5min`, `OnCalendar=weekly` and `Persistent=true` calls `bookshop-bandit run`. All steps are idempotent, so a missed or repeated run is harmless.

**Backup:** `export json` after every run, committed to a per-instance git repository. The JSON plus `import json` rebuilds the database on any machine; the photo store is included in each host's normal backups.

**Security**

- No listening ports. Remote administration is over SSH or Tailscale.
- Secrets (Fastmail API token, any LLM API key, Google Books key, publish SSH key) live in `~/.config/bookshop-bandit/secrets.toml` (mode 600) or environment variables, scoped minimally.
- Feed sender authentication through each plugin's `sender_verified` (DMARC result plus an allow-list for JMAP); unverified mail is quarantined. Attachment types limited to JPEG, PNG, HEIC and plain text, each 25 MB or less.
- Enforced in the core: feed-derived input can only create staged items or LLM tasks (SC-15), and task output is schema-validated before use.
- Agent-side controls (skill rules, session permissions, headless-agent sandboxing) sit outside the core and are documented in `docs/agent-security.md`.
- Photos and crops are never published.

**Cost:** the default interactive provider adds no per-call cost. API providers are capped by `llm.max_tasks_per_run`, with token use logged per run.

**Hosts:** Attic runs on the home server; Office runs on a personal laptop that stays there. Either can sleep freely, because the timer catches up. Host hardening (disk encryption, backup of the photo store) belongs to each host's own setup, not to the app.

## Milestones

The MVP is M1, M4, M3 and M5, built in that order; the rest follow by priority. Each milestone ends with a working, tested slice.

**MVP**

1. **M1 Core:** monorepo, schema (authors, publishers, series, tags), migrations, instance identity, normaliser, location tree with aliases, Open Library and Google Books providers, `add --isbn`, `search`, `show`, `context`, event log, JSON round trip.
2. **M4 Staging, vision and LLM tasks:** `stage *`, matching and scoring, the duplicate rule, the task queue with the interactive provider, `vision prep` (classical OpenCV, OCR, barcodes), the evaluation set, and the `shelf-photo` skill with profile support.
3. **M3 Publish:** policy (including tag-group visibility), `PublicSnapshot`, JSON Schema, `json` publisher, `local` and `rsync` targets, opt-in push, leak test, `instance fork`, and a merge fixture of three instances for the viewer project.
4. **M5 Feeds and notifications:** `FeedSource` and `Notifier` ports, the JMAP feed and notifier plugins, routing, sender verification, receipts, quarantine, numbered reports with reply handling, the `bookshop-bandit run` timer.

**After the MVP, by priority**

1. **M6 GUI:** MVP scaffold, review queue and photo screens first, then catalogue, locations and publish preview; CLI parity test.
2. **M8 Multi-instance extras:** `transfer`, `peers pull`, `link`/`unlink`, extra publishers (`sqlite`, `markdown`, `feed`) and targets, further LLM providers.
3. **M7 Audit:** `audit *` commands, reconciliation, the `shelf-audit` skill, the audit screen.
4. **M2 Barcode:** `scan` session, `import isbns`, duplicate verification at the scanner.
