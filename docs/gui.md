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
| Review | Spine crop, its place on the shelf photo, and ranked candidates | `stage list`, `stage resolve`, `stage reject`, `stage retry` |
| Photos | Shelf photo with numbered regions; click one to open its question or copy | `photos list`, `photos show` |
| Catalogue | Browse, edit, move, tag and remove; merge authors and publishers | `search`, `show`, `edit`, `move`, `tag`, `untag`, `set-visibility`, `remove`, `authors merge`, `publishers merge` |
| Locations | Drag copies onto a location; add, rename, alias | `locations …`, `move` |
| Publish preview | What the next snapshot adds, changes and removes; never pushes | `publish --dry-run --diff` |

## Review keys

| Key | Action |
| --- | --- |
| `1`–`5` | Add the book as that candidate |
| `e` | Correct the selected candidate, then add it |
| `m` | Enter the book by hand |
| `i` | Look up an ISBN |
| `s` | Skip: leave it staged and go to the next |
| `r` or `Delete` | Reject (asks first; `y` confirms) |

Below the crop, Review shows the book's surroundings on the shelf photo, with its
edges outlined.

## Other keys

| Key | Action |
| --- | --- |
| `Ctrl+F` | Search the catalogue, from any screen |
| `Ctrl+S` | Save the changes to the record on the Catalogue screen |
| `Delete` | On the Catalogue list, remove what is selected (asks first) |
| `F5` | Redraw the current screen |

Click a column header on the Catalogue list or the Locations copy table to sort by
it; click again to reverse.

## Selecting several

The Review and Catalogue lists and the Locations copy table take Ctrl-click,
Shift-click and Ctrl+A.

- **Review:** *Add top matches* adds each selected book as its first candidate.
  One with no candidate, no location or a possible duplicate stays in the queue.
  `r` rejects them all. "Goes to" sets the location for every selected book.
  Both ask first.
- **Catalogue:** change visibility or remove; tag records of one kind; move
  copies. A change applies to all of them or, if any fails, to none. Ctrl+A
  selects the rows on show, not those inside closed branches.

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
