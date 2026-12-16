# Desktop editor (`bookshop-bandit-gui`)

A local window for reviewing and correcting by eye. It uses the same core
services as the CLI, opens no network listener, and every change it can make has
a CLI equivalent.

```sh
uv run bookshop-bandit-gui --instance ~/books/attic     # from the repo
uv tool install --from ./packages/bookshop-bandit-gui bookshop-bandit-gui
```

It finds the instance the same way the CLI does (`--instance`,
`$BOOKSHOP_BANDIT_INSTANCE`, then the default directory). Changes appear in the event
log with source `gui`.

| Screen | What it does | Same as |
| --- | --- | --- |
| Review | Spine crop, its place on the shelf photo, and ranked candidates | `stage list`, `stage resolve [--same-copy]`, `stage reject`, `stage retry`, `photos outline` |
| Photos | Shelf photo with numbered regions; click one to open its question or copy; draw location areas | `photos list`, `photos show`, `photos area add`, `photos area remove` |
| Catalogue | A book's work, edition and copy at once, with the copy's shelf photos; edit, move, tag and remove; merge authors and publishers | `search`, `show`, `edit [--unlock]`, `move`, `tag`, `untag`, `set-visibility`, `remove`, `authors merge`, `publishers merge` |
| Locations | Drag copies onto a location; add, rename, alias | `locations …`, `move` |
| Publish preview | What the next snapshot adds, changes and removes; never pushes | `publish --dry-run --diff` |

## Review keys

| Key | Action |
| --- | --- |
| `1`–`5` | Add the book as that candidate |
| `c` | Same copy seen again: add nothing (on a possible duplicate from a photo) |
| `e` | Correct the selected candidate, then add it |
| `m` | Enter the book by hand |
| `i` | Look up an ISBN |
| `s` | Skip: leave it staged and go to the next |
| `r` or `Delete` | Reject (asks first; `y` confirms) |

Review shows a photographed book at three levels: the whole shelf photo, small,
with the book marked (to find where it was taken); the book's surroundings, with
its edges outlined (to see whether it has moved since); and the book alone (what
was read). Beside the whole photo is the book's crop, and below them its surroundings. Drag a corner to correct the outline: it is saved in the catalogue
(`photo_regions.quad`) and the crop is cut again. Preparing the photo again with
`--force` replaces its regions, and the corrections with them.

## Location areas

On Photos, *Draw area* lets you click the corners of a shelf or a pile. Double-click,
press Enter or click the first corner again to close it, then pick the location;
Backspace takes a corner back and Esc gives up. Every book centred inside is at that
location, including books already catalogued. Right-click in an area to remove it.

A book photographed twice goes where the latest photo shows it, unless you have
moved it since. For that, the second sighting has to be tied to the first: answer
the *possible duplicate* with *Same copy (c)* instead of adding another copy.

When a book you add is already held, or `c` could mean more than one held copy, Review
shows them side by side: the book in its surroundings on this photo, and each held copy
where it was last photographed. Choose *Same copy, seen again* under the one it is, or
*Another copy* to add it. A copy already in the same photo cannot be this book again, so
it has no such button.

## Match colours and ISBNs

The queue's *Match* column is the best candidate's score: green from 95% (likely
right), amber from 75% (look twice), red below that (probably not), white when
there are no candidates. The score compares the title and author read from the
spine with the provider's, so a right book whose author is listed in another
script or spelling scores low. Click *Match* or *Book* to sort; a third click
returns to oldest first.

Each candidate's ISBNs link to Open Library, or to Google Books when only Google
Books knew the book; right-click for either site. A title match names a work, not
an edition, so it lists ISBNs that *editions include*; adding it stores no ISBN
on your copy.

In the Review table a barcode marks a book with an ISBN (its own or its work's). In
the Catalogue and Locations tables it marks a book managed by its ISBN, and a pencil
one we keep by hand (see below).

## Catalogue

Select a book and the whole of it is shown at once: its work, one edition and one
copy of that edition. A book with several editions or copies has a list at the top
of the edition or copy part to switch between them. It starts at the first copy
still held. Authors and publishers are shown with the work and edition; change
them under *Authors* and *Publishers*.

A copy that was photographed shows its shelf photos at the same three levels as
Review. When it was photographed more than once, a list chooses the photo, newest
first.

**Managed by ISBN.** A work or edition with an ISBN takes its details from the book
providers. Its fields are greyed out. *Edit by hand…* at the bottom unlocks the
book's work and the edition shown, after asking. From then on they are kept by
hand and the list shows them with a pencil. In the CLI, `edit ID --unlock
field=value` does the same, and without `--unlock` such an edit is refused (exit
2). A copy (where it is, its condition and notes) is never managed.

Some titles and authors need fonts your system may not have (Japanese, Chinese
and Korean show as squares without them): on Arch, `noto-fonts-cjk`.

## Other keys

| Key | Action |
| --- | --- |
| `Ctrl+F` | Search the catalogue, from any screen |
| `Ctrl+S` | Save the changes to the book or record on the Catalogue screen |
| `Delete` | On the Catalogue list, mark the copy shown, or the selected books' copies, removed (asks first) |
| `F5` | Redraw the current screen |

Click a column header on the Catalogue list or the Locations copy table to sort by
it (the Review queue too: see above); click again to reverse.

## Selecting several

The Review and Catalogue lists and the Locations copy table take Ctrl-click,
Shift-click and Ctrl+A.

- **Review:** *Add top matches* adds each selected book as its first candidate.
  One with no candidate, no location or a possible duplicate stays in the queue.
  `r` rejects them all. "Goes to" sets the location for every selected book.
  Both ask first.
- **Catalogue:** change visibility, tag, move or remove several books. Moving
  or removing them moves or removes every copy they hold. A change applies to
  all of them or, if any fails, to none.
- **Locations:** drag the selected copies onto a location. The location they would
  go to is highlighted. Hold the drag over a closed location to open it.

## Alongside agents and the timer

The window checks the event log every three seconds and redraws when something
else changed the catalogue. Text you have typed but not saved is kept, and saving
sends only the fields you changed. If an item's candidates changed while you were
looking, a number key does nothing but show you the new list.

## Structure

`bookshop_bandit_gui/presenters/` is pure Python with one presenter per screen and a
`Protocol` for its view; `bookshop_bandit_gui/views/` holds the passive Qt widgets.
Presenters read on the UI thread and send every write or lookup to a single worker
thread (`runner.py`). A user event is an `on_*` method marked `@action("cli
command", "--options")` or `@navigation`; `tests/test_m6_parity.py` checks each
one against the real CLI.

The blocks are drawn in [structure](diagrams/structure.md#system-and-packages). The review
groups and the actions on them are in [ingestion](diagrams/ingestion.md#review-groups-and-resolution).
