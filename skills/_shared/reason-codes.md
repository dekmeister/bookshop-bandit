# Reason codes

Staged items carry one or more machine-readable reason codes in `flags`.

| Code | Meaning | Usual question or action |
| --- | --- | --- |
| `NO_MATCH` | No provider knows this ISBN or title | Ask for an ISBN or enter manually (`--manual --set title=…`) |
| `MULTIPLE_CANDIDATES` | Several works fit; none clearly best | List the top candidates by number |
| `LOW_CONFIDENCE` | The reading or the best match is weak | Confirm the title, or pick a candidate |
| `NO_ISBN` | No valid ISBN (title read from a spine, or a non-ISBN barcode) | Usually just confirm the single candidate |
| `NO_LOCATION` | No known location from the session, message or profile | Ask where it is shelved |
| `POSSIBLE_DUPLICATE` | Same ISBN, or another edition of the same work, already held or staged | "You already have one in X. Another copy?" |
| `PARTIAL_SPINE` | Region holds part of a spine, several books, or a book was missed between regions | Confirm the title |
| `UNREADABLE_REGION` | The region could not be read | Skip, or ask for the title |
| `AUTHOR_AMBIGUOUS` | An author nearly matches an existing one without a shared key | Accepting creates a separate author; merge later with `authors merge` if they are the same person |
| `CORRECTION_CONFLICT` | A reply contradicts the catalogue or another answer | Ask again, quoting both |

Auto-accept (no question at all) needs all four: a valid ISBN checksum, exactly
one provider match, a known location, and no copy of that book already held.
