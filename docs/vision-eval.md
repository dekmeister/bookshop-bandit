# Vision evaluation set

Thresholds for segmentation and matching must come from labelled real photos,
not guesses (SC-14). The synthetic shelves in the test suite only prove the
pipeline runs end to end; real spines are glossy, worn, patterned and touching.

## Building the set

About 20 photos from both sites, taken per `skills/_shared/capture-guidance.md`,
plus a few deliberately hard ones (glare, angle, face-out books, stacks).

```
eval/
  labels.json
  attic-study-1.jpg
  attic-study-1.readings.json   # optional: a read_regions output for this photo
```

`labels.json`:

```json
[{"photo": "attic-study-1.jpg", "location": "Attic/Study/Case 2",
  "regions": [{"kind": "spine", "bbox": [x, y, w, h], "title": "Piranesi", "isbn": "9781526622426"},
              {"kind": "spine", "bbox": [x, y, w, h], "readable": false}],
  "readings": "attic-study-1.readings.json"}]
```

Boxes are in the photo's pixel coordinates after EXIF orientation. Label every
book you can see. Mark `"readable": false` on a book nobody could read from the
photo (hidden behind an ornament, spine turned away): it counts neither towards
recall nor against a box that finds it.

Keep real photos and labels out of the repo: they show people's homes.

### Starting from the LLM tiles

Labelling every book by hand is slow. Photos read by the tiles pipeline already have an
outline and a reading for each book:

```sh
bookshop-bandit vision labels PHOTO_ID [PHOTO_ID …] --out eval/
```

This copies each photo into `eval/` and replaces its entry in `labels.json`. Each region
also carries its 4-corner `quad`. Entries are marked `"reviewed": false`: correct the
boxes (missed books, guesses, merged spines), then set `"reviewed": true`. Only reviewed
entries count as ground truth, for scoring and for training a learned segmenter.

## Scoring

A box matches a labelled book when they overlap by 0.6 of the smaller and the
box is at least half the book's thickness and length, and no more than twice
either. Thickness is width for an upright book, height for one lying flat, so
one box over a whole pile matches none of its books. A leaning box is measured
along its own sides, since its crop is cut along them. Each box matches one
book at most.

`legacy_recall` and `legacy_precision` are the older, looser rule (widths only),
kept so earlier numbers can be compared.

## Running

```sh
bookshop-bandit vision eval eval/ --json        # add --ocr to include OCR in the run
```

Reports segmentation recall and precision, barcode accuracy, and with readings
the title accuracy and the false auto-accept rate (target: zero). Since title-only
reads can be auto-accepted, a confident misreading counts here, so give readings
the confidence the reader actually had. Set
`match.auto_threshold`, `match.margin` and `match.read_confidence` from these
numbers, and set recall targets once the first labelled photos exist.

## Current status

Four real photos, 181 readable books: a flat stack, upright books on shelves
with ornaments, cookbooks behind a drying rack, and short piles in columns with
frames and a plant.

| Photo | Before: recall / precision | After |
|---|---|---|
| flat stack (10) | 0.60 / 0.50 | 0.90 / 0.35 |
| upright shelves (80) | 0.23 / 0.69 | 0.71 / 0.66 |
| cookbooks, rack (51) | 0.16 / 0.40 | 0.71 / 0.51 |
| piles in columns (40) | 0.08 / 0.09 | 0.58 / 0.39 |
| all (181) | 0.19 / 0.39 | 0.69 / 0.52 |

Synthetic shelves, seeds 100–103 (not used for tuning):

| Case | Before | After |
|---|---|---|
| `make_shelf` | 0.94 / 0.81 | 0.97 / 0.95 |
| `make_flat_stack` | 0.22 / 0.21 | 0.85 / 0.68 |
| `make_cluttered_shelf` | 0.74 / 0.62 | 0.93 / 0.95 |
| `make_perspective_shelf` | 0.00 / 0.01 | 0.97 / 0.92 |
| `make_stack_columns` | 0.05 / 0.19 | 0.66 / 0.78 |
| `make_mixed_shelf` | 0.68 / 0.81 | 0.87 / 0.94 |

The classical segmenter misses the 0.9 recall target on three of the four
photos. What remains:

- **Touching spines of one colour** (a run of one publisher's series) merge:
  nothing marks the boundary but a hairline shadow.
- **Tops and ends**: a box cut short of a tall book's top, or running on past a
  short one, fails the length test.
- **Piles behind clutter**: short piles partly hidden by a plant or frames
  break into pieces or are missed.
- **Precision**: boxes on shelf fronts, curtains and frames, mostly where a
  board or frame has parallel edges like a book's.

Two parameters are sensitive: `CELL` and `DOMINANCE` at ±20% cost up to 0.37
recall on the cookbook photo. The others move overall recall by 0.05 at most.
