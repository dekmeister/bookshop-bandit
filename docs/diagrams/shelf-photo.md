# Shelf photo (sequence)

A SysML sequence diagram of the `shelf-photo` skill, drawn as a Mermaid sequence
diagram. A new photo first goes through the privacy screen (the `opt` block after
`vision prep`): personal items are found on a small preview, fixed on close-ups and
blacked out for good before anything else is made from the photo. The `alt` block then
shows the two pipelines that `vision prep` can run: `classical`
(the default) and `tiles` (`vision.pipeline = "tiles"`). Prose:
[spec.md › Skills](../spec.md#skills), [spec.md › Photo pipeline](../spec.md#photo-pipeline).
Procedure: [skills/shelf-photo/SKILL.md](../../skills/shelf-photo/SKILL.md).

Every call to the CLI passes `--json`. The diagram leaves the flag out.

```mermaid
sequenceDiagram
  autonumber
  actor U as Person
  participant S as Skill session
  participant C as CLI + core
  participant X as Photo redactor (subagent)
  participant R as Tile readers (subagents)
  participant P as Book providers

  U->>S: shelf photo, and where it is
  S->>C: feeds process
  S->>C: context
  C-->>S: locations + aliases, profile, thresholds, staged, tasks, held mail
  S-->>U: held mail and its reasons, if any

  opt LLM provider is interactive and tasks are queued
    loop until tasks next returns null
      S->>C: tasks next
      C-->>S: task (claimed under a lease)
      S->>C: tasks submit ID --output FILE
    end
  end

  S->>C: vision prep PHOTO --location L
  Note over C: apply EXIF orientation, hash (de-duplicates), store under data/photos/

  opt photo not yet screened (vision.redact.mode = llm)
    Note over C: 768 px preview framed by a ruler, one redact_photo task; nothing else cut yet
    C-->>S: pipeline redact, task id
    S->>C: tasks next --kind redact_photo --all
    C-->>S: task ids only, no images
    S->>X: photo-redactor.md, task ids (up to 6 photos), output folder
    X->>C: tasks show ID
    C-->>X: preview, instructions, schema
    X->>C: tasks submit ID --output FILE (rough outlines and kinds)
    opt items found
      Note over C: a close-up of each item, one redact_refine task
      X->>C: tasks show REFINE_ID
      C-->>X: close-ups, rough outlines
      X->>C: tasks submit REFINE_ID --output FILE (exact edges, or drop)
    end
    Note over C: paint the items black into the stored photo for good, delete preview and close-ups, carry on with the prep
    X-->>S: one line per photo, counts by kind only
    S->>C: vision prep PHOTO --location L (again: returns the prep's result)
  end

  alt pipeline = classical
    Note over C: segment from book edges, OCR hints, barcodes
    C-->>S: overview, contact sheets, regions
    S->>S: read the overview and every sheet
    S->>C: stage add --batch regions.json
    C->>C: validate against stage-add.json
    C->>P: search_batch, search, lookup_isbn
    P-->>C: candidates
    C->>C: ingest() each reading
    C-->>S: counts, review groups, one line per question
  else pipeline = tiles
    Note over C: overlapping tiles framed by rulers, one read_tile task per tile
    C-->>S: pipeline tiles, task count
    S->>C: tasks next --kind read_tile --all
    C-->>S: task ids only, no images
    par one subagent per tile (2 photos, 12 subagents at most)
      S->>R: tile-reader.md, task id, output path
      R->>C: tasks show ID
      C-->>R: tile image, bounds, instructions, schema
      R->>R: outline and read every book in the tile
      R->>C: tasks submit ID --output FILE
      C->>C: validate against read_tile.json, mark done
    end
    Note over C: on the last tile of the photo: merge views across tiles, build crops, overview, manifest and photo_regions
    C->>P: search_batch, search, lookup_isbn
    P-->>C: candidates
    C->>C: ingest() each merged reading, in the same transaction
    C-->>R: merged, counts, review groups
    R-->>S: one line each, the last one with the counts
    S->>C: stage list --photo ID
    C-->>S: the questions
  end

  S-->>U: counts accepted, then one numbered list of questions
  U->>S: short answers (7: 1994, 12: skip, yes to the exact group)
  S->>C: stage resolve ID, stage confirm ID…, stage reject ID
  C-->>S: accepted, or exit 3 with what is still needed
  S-->>U: final counts. Anything unanswered stays staged
```

**Properties the sequence keeps:**
- The skill writes only through `stage` and `tasks submit`. Tile readers write only
  through `tasks submit`.
- Tile images never enter the skill session's context. Only task IDs and summary lines
  come back.
- A tile whose reader fails stays claimed until its lease runs out. The skill then
  claims it again for a new subagent.
- `stage confirm` needs one yes from the person, given after they have seen the titles.
