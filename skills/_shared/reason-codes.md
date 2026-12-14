# Reason codes

Staged items carry one or more machine-readable reason codes in `flags`.

| Code | Meaning | Usual question or action |
| --- | --- | --- |
| `NO_MATCH` | No provider knows this ISBN or title | Ask for an ISBN or enter manually (`--manual --set title=…`) |
| `MULTIPLE_CANDIDATES` | Several works fit; none clearly best | List the top candidates by number |
| `LOW_CONFIDENCE` | The reading or the best match is weak | Confirm the title, or pick a candidate |
| `NO_ISBN` | No valid ISBN (title read from a spine, or a non-ISBN barcode) | Usually just confirm the single candidate |
| `NO_LOCATION` | No known location from the session, message or profile | Ask where it is shelved |
| `POSSIBLE_DUPLICATE` | Same ISBN, or another edition of the same work, already held or staged. On a book from a photo, `duplicate.reason` says why: `moved` (seen before at another place), `reshoot` (seen before here, when reshoots are asked), or `second_copy_…` (`same_photo`, `other_isbn`, `other_publisher`, `other_number`, `several`) | Moves: "Last seen in X. Moved here?" (`stage confirm`, or `--same-copy`). Second copies: "You already have one in X. Another copy?" |
| `PARTIAL_SPINE` | A book read from a `split` region or a `missed` entry with no title, or with a confidence missing or below `match.partial_confidence` (0.9); and every book of a split region that has a barcode but no ISBN of its own, since that barcode belongs to one of them at most | Confirm the title |
| `UNREADABLE_REGION` | The region could not be read | Skip, or ask for the title |
| `AUTHOR_AMBIGUOUS` | An author nearly matches an existing one without a shared key | Accepting creates a separate author; merge later with `authors merge` if they are the same person |
| `CORRECTION_CONFLICT` | A reply contradicts the catalogue or another answer | Ask again, quoting both |

Auto-accept (no question at all) needs exactly one provider match, a known
location, and no copy of that book already held or waiting in staging. With an
ISBN (typed, scanned, or a barcode in the photo) nothing more is needed. A
title read from a spine is also accepted, still flagged `NO_ISBN`, when nothing
about it is ambiguous: an author was read, the reader's confidence is at least
`match.title_accept_confidence` (0.9), and exactly one work's title and author
equal the reading. Different editions of that work are one match.
