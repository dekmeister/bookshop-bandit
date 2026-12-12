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
  "regions": [{"kind": "spine", "bbox": [x, y, w, h], "title": "Piranesi", "isbn": "9781526622426"}],
  "readings": "attic-study-1.readings.json"}]
```

Boxes are in the photo's pixel coordinates after EXIF orientation.

## Running

```sh
shelfcat vision eval eval/ --json        # add --ocr to include OCR in the run
```

Reports segmentation recall and precision, barcode accuracy, and with readings
the title accuracy and the false auto-accept rate (target: zero). Set
`match.auto_threshold`, `match.margin` and `match.read_confidence` from these
numbers, and set recall targets once the first labelled photos exist.

## Current status

Measured on synthetic shelves only (recall 0.91–0.98, precision 0.75–0.93;
residual errors are over-splits of spines with high-contrast lettering, which
the reader marks with `same_book_as`). Real-photo numbers: not yet measured.
