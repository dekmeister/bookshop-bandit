"""Catalogue: browse and edit works, editions and copies; merge authors and publishers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Protocol

from bookshop_bandit_core import catalogue, locations, tags
from bookshop_bandit_core.app import App
from bookshop_bandit_core.errors import NotFound

from .base import Presenter, ScreenView, action, field_label, navigation

PAGE = 200  # works listed at once; searching narrows it
KINDS = ("work", "author", "publisher")
LONG_FIELDS = {"notes"}  # may run to several lines
HIDDEN_FIELDS = {"parent_id"}  # holds an internal id, which people never type (SC-19)


@dataclass
class Node:
    id: str
    text: str
    detail: str = ""
    children: list["Node"] = field(default_factory=list)
    has_isbn: bool | None = None  # managed by its ISBN; None: not a book, so no icon


@dataclass
class Field:
    name: str
    label: str
    value: str
    choices: tuple[str, ...] = ()
    long: bool = False


@dataclass
class Shot:
    """A shelf photo the copy was seen in: the whole photo, the book's place on it, its crop."""

    label: str
    path: str
    quad: tuple[tuple[float, float], ...]
    crop: str | None = None


@dataclass
class Record:
    id: str
    entity: str
    heading: str
    fields: list[Field]
    visibility: str  # public | private | default
    tags: list[str]
    tag_choices: list[str]
    taggable: bool
    removable: bool
    location: str | None = None  # id, for copies
    locations: list[tuple[str, str]] | None = None  # (id, path), for what can be moved
    ids: list[str] = field(default_factory=list)  # what changes apply to
    detail: str = ""  # what the form cannot change here: authors, publishers
    managed: bool = False  # its details come from its ISBN: locked until unlocked
    copy_ids: list[str] = field(default_factory=list)  # the copies a move or removal takes
    photos: list[Shot] = field(default_factory=list)


@dataclass
class Section:
    """One part of what is shown: a book is its work, an edition and a copy of it."""

    record: Record
    choices: list[tuple[str, str]] = field(default_factory=list)  # (id, label) to switch to


class CatalogueView(ScreenView, Protocol):
    def show_list(
        self,
        kind: str,
        query: str,
        nodes: list[Node],
        current: str | None,
        *,
        selected: list[str] = (),
    ) -> None: ...

    def show_sections(self, sections: list[Section], *, fresh: Iterable[str] = ()) -> None:
        """Redraw the forms. A record already shown keeps what the user has typed
        (``keep_typed``) unless its id is in ``fresh``, so polling never loses an edit."""

    def has_unsaved_edits(self) -> bool: ...

    def choose(self, question: str, options: list[str]) -> int | None: ...


def keep_typed(old: Record | None, typed: dict[str, str], new: Record) -> dict[str, str]:
    """Form values after a redraw: a field edited but not yet saved keeps the typed text."""
    was = {f.name: f.value for f in old.fields} if old and old.id == new.id else {}
    return {
        f.name: typed[f.name] if f.name in was and typed[f.name] != was[f.name] else f.value
        for f in new.fields
    }


def _form_text(name: str, value: Any) -> str:
    """As a form can hold it, so that showing a record never looks like editing it."""
    text = "" if value is None else str(value)
    return text.strip() if name in LONG_FIELDS else " ".join(text.split())


PLURALS = {"copy": "copies", "series": "series"}


def _count(number: int, entity: str) -> str:
    return f"{number} {PLURALS.get(entity, entity + 's')}"


def _join(*parts: Any) -> str:
    return ", ".join(str(p) for p in parts if p)


def _held(copies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in copies if c["status"] in catalogue.ACTIVE_COPY]


def _work_node(w: dict[str, Any]) -> Node:
    held = [c for e in w["editions"] for c in _held(e["copies"])]
    places = {c["location"] or "No location" for c in held}
    where = places.pop() if len(places) == 1 else _count(len(held), "copy") if held else ""
    detail = _join(*w["authors"], w["first_published_year"])
    return Node(
        w["work_id"], w["title"], f"{detail} · {where}" if where else detail, [], w["managed"]
    )


def _edition_label(e: dict[str, Any]) -> str:
    text = _join(e["year"], e["format"], *e["publishers"]) or "Edition"
    return f"{text} · ISBN {e['isbn13']}" if e["isbn13"] else text


def _copy_label(c: dict[str, Any]) -> str:
    return f"{c['location'] or 'No location'} · {c['status']}"


def _first(ids: list[str], wanted: str | None, preferred: list[str]) -> str | None:
    """Keep the choice if it is still there, else the first preferred, else the first."""
    if wanted in ids:
        return wanted
    return (preferred or ids or [None])[0]


class CataloguePresenter(Presenter):
    reads = ("search", "show", "authors list", "publishers list")

    def __init__(self, *args: Any):
        super().__init__(*args)
        self.kind = "work"
        self.query = ""
        self.selected: str | None = None  # the row with the focus
        self.marked: list[str] = []  # every highlighted row
        self.edition_id: str | None = None  # within the book shown
        self.copy_id: str | None = None
        self.sections: list[Section] = []

    @property
    def records(self) -> dict[str, Record]:
        """What is shown, by entity: work, edition and copy for a book."""
        return {s.record.entity: s.record for s in self.sections}

    def _section(self, record_id: str) -> Record | None:
        return next((s.record for s in self.sections if s.record.id == record_id), None)

    # -- drawing -------------------------------------------------------------------------
    def refresh(self) -> None:
        self.view.show_list(
            self.kind, self.query, self._nodes(), self.selected, selected=list(self.marked)
        )
        self._show_sections()

    def _nodes(self) -> list[Node]:
        if self.kind == "work":
            found = catalogue.search(self.app, self.query, limit=PAGE + 1)
            if len(found) > PAGE:
                self.view.show_message(f"Showing the first {PAGE}; search to narrow the list.")
            return [_work_node(w) for w in found[:PAGE]]
        wanted = self.query.strip().casefold()
        counted = "works" if self.kind == "author" else "editions"
        return [
            Node(r["id"], r["name"], f"{r[counted]} {counted}")
            for r in catalogue.list_entities(self.app, self.kind)
            if wanted in r["name"].casefold()
        ]

    def _show_sections(self, *, fresh: Iterable[str] = ()) -> None:
        found = []
        for entity_id in self.marked:
            try:
                found.append(self._record(entity_id))
            except NotFound:  # removed or merged, here or by another process
                pass
        self.marked = [r.id for r in found]
        if self.selected not in self.marked and len(found) < 2:
            self.selected = self.marked[0] if found else None
        if len(found) > 1:
            self.sections = [Section(self._selection(found))]
        elif found and found[0].entity == "work":
            self.sections = self._book(found[0])
        else:
            self.sections = [Section(r) for r in found]
        self.view.show_sections(self.sections, fresh=list(fresh))

    def _book(self, work: Record) -> list[Section]:
        """A work with one of its editions and one copy of that, each chosen from the rest."""
        summary = catalogue.work_summary(self.app, work.id)
        editions = summary["editions"]
        self.edition_id = _first(
            [e["id"] for e in editions],
            self.edition_id,
            [e["id"] for e in editions if _held(e["copies"])],
        )
        sections = [Section(work)]
        if not self.edition_id:
            self.copy_id = None
            return sections
        sections.append(
            Section(
                self._record(self.edition_id),
                [(e["id"], _edition_label(e)) for e in editions] if len(editions) > 1 else [],
            )
        )
        copies = next(e for e in editions if e["id"] == self.edition_id)["copies"]
        self.copy_id = _first(
            [c["id"] for c in copies], self.copy_id, [c["id"] for c in _held(copies)]
        )
        if self.copy_id:
            sections.append(
                Section(
                    self._record(self.copy_id),
                    [(c["id"], _copy_label(c)) for c in copies] if len(copies) > 1 else [],
                )
            )
        return sections

    def _selection(self, records: list[Record]) -> Record:
        """Several records as one: what can be changed about all of them together."""
        kinds = {r.entity for r in records}
        entity = kinds.pop() if len(kinds) == 1 else "record"
        same_kind = entity != "record"
        visibility = {r.visibility for r in records}
        copies: list[dict[str, Any]] = []
        if entity == "work":  # moving or removing several books moves or removes their copies
            copies = [
                c
                for r in records
                for e in catalogue.work_summary(self.app, r.id)["editions"]
                for c in _held(e["copies"])
            ]
            places = {catalogue.show(self.app, c["id"])["location_id"] for c in copies}
        else:
            places = {r.location for r in records}
        movable = entity == "copy" or bool(copies)
        return Record(
            id="+".join(sorted(r.id for r in records)),
            entity=entity,
            heading=f"{_count(len(records), entity)} selected",
            fields=[],
            visibility=visibility.pop() if len(visibility) == 1 else "",
            tags=sorted({t for r in records for t in r.tags}) if same_kind else [],
            tag_choices=records[0].tag_choices if same_kind else [],
            taggable=same_kind and records[0].taggable,
            removable=entity == "copy" or bool(copies),
            location=places.pop() if len(places) == 1 else None,
            locations=self._places() if movable else None,
            ids=[r.id for r in records],
            copy_ids=[c["id"] for c in copies] if entity == "work" else [r.id for r in records],
        )

    def _places(self) -> list[tuple[str, str]]:
        return [(x["id"], x["path"]) for x in locations.flat(self.app)]

    def _record(self, entity_id: str) -> Record:
        r = catalogue.show(self.app, entity_id)
        entity = r["entity"]
        is_copy = entity == "copy"
        taggable = entity in tags.APPLIES_TO
        detail = ""
        if entity == "work":
            heading = r["title"]
            detail = _join(*(a["name"] for a in r["authors"]))
            if r.get("series"):
                number = f" #{r['series_index']}" if r.get("series_index") else ""
                detail = _join(detail, f"series: {r['series']}{number}")
        elif entity == "edition":
            publishers = [p["name"] for p in r["publishers"]]
            heading = _edition_label({**r, "publishers": publishers})
            detail = f"Published by {_join(*publishers)}" if publishers else ""
        elif is_copy:
            heading = _copy_label(r)
        else:
            heading = r.get("name") or ""
        return Record(
            id=entity_id,
            entity=entity,
            heading=heading,
            fields=[
                Field(
                    name,
                    field_label(name),
                    _form_text(name, r.get(name)),
                    catalogue.COPY_STATUSES if name == "status" else (),
                    name in LONG_FIELDS,
                )
                for name in catalogue.EDITABLE.get(entity, {})
                if name not in HIDDEN_FIELDS
            ],
            visibility=r.get("visibility") or "default",
            tags=[f"{g}:{v}" for g, values in r.get("tags", {}).items() for v in values],
            tag_choices=(
                [
                    f"{g['name']}:{v['value']}"
                    for g in tags.list_groups(self.app)
                    if g["applies_to"] == entity
                    for v in g["values"]
                ]
                if taggable
                else []
            ),
            taggable=taggable,
            removable=is_copy,  # a work or edition goes once its copies have (`remove` in the CLI)
            location=r.get("location_id") if is_copy else None,
            locations=self._places() if is_copy else None,
            ids=[entity_id],
            detail=detail,
            managed=bool(r.get("managed")),
            copy_ids=[entity_id] if is_copy else [],
            photos=[
                Shot(
                    _join((s["taken_at"] or "")[:10], s["location"] or "no location"),
                    s["path"],
                    tuple((x, y) for x, y in s["quad"]),
                    s["crop"],
                )
                for s in r.get("photos", [])
            ],
        )

    # -- navigation ------------------------------------------------------------------------
    @navigation
    def on_kind(self, kind: str) -> None:
        if kind != self.kind and self._may_leave():
            self.kind, self.query, self.selected, self.marked = kind, "", None, []
            self._show_sections()
        self.refresh()

    @navigation
    def on_search(self, query: str) -> None:
        self.query = query
        self.refresh()

    @navigation
    def on_select(self, entity_id: str, selected: list[str] | None = None) -> None:
        """``entity_id`` has the focus; ``selected`` is everything highlighted."""
        marked = list(selected or [entity_id])
        if len(marked) == 1:
            entity_id = marked[0]
        if set(marked) == set(self.marked):
            self.selected = entity_id
            return
        if self._may_leave():
            self.selected, self.marked = entity_id, marked
            self.edition_id = self.copy_id = None  # another book starts at its first copy
            self._show_sections()
        else:
            self.refresh()  # puts the highlight back on the record being edited

    @navigation
    def on_choose_edition(self, edition_id: str) -> None:
        if edition_id != self.edition_id and self._may_leave():
            self.edition_id, self.copy_id = edition_id, None
        self._show_sections()

    @navigation
    def on_choose_copy(self, copy_id: str) -> None:
        if copy_id != self.copy_id and self._may_leave():
            self.copy_id = copy_id
        self._show_sections()

    @navigation
    def on_open(self, entity_id: str) -> None:
        """Jump here from another screen: list the record's book and show the record."""
        if not self._may_leave():
            return
        r = catalogue.show(self.app, entity_id)
        self.kind = "work"
        if r["entity"] == "copy":
            work_id, self.edition_id, self.copy_id = r["work"]["id"], r["edition"]["id"], entity_id
        elif r["entity"] == "edition":
            work_id, self.edition_id, self.copy_id = r["work"]["id"], entity_id, None
        else:
            work_id, self.edition_id, self.copy_id = entity_id, None, None
        self.query = r["work"]["title"] if "work" in r else r["title"]
        self.selected, self.marked = work_id, [work_id]
        self.refresh()

    def _may_leave(self) -> bool:
        return not self.view.has_unsaved_edits() or self.view.confirm("Discard unsaved changes?")

    # -- changes ---------------------------------------------------------------------------
    @action("edit")
    def on_save(self, typed: dict[str, dict[str, str]]) -> None:
        """``typed``: the form values of each record, by id. Saves what changed, in one write."""
        changes: dict[str, dict[str, str]] = {}
        labels = []
        for record_id, values in typed.items():
            record = self._section(record_id)
            if not record:
                continue
            before = {f.name: f.value for f in record.fields}
            changed = {k: v for k, v in values.items() if k in before and v != before[k]}
            if changed:
                changes[record_id] = changed
                labels += [f.label for f in record.fields if f.name in changed]
        if not changes:
            self.view.show_message("Nothing to save.")
            return

        def command(app: App) -> None:
            with app.write():
                for record_id, changed in changes.items():
                    catalogue.edit(app, record_id, changed)

        def saved(_res: Any) -> None:
            self._show_sections(fresh=changes)  # shows values as stored, e.g. a tidied ISBN
            self.view.show_message(f"Saved: {_join(*labels)}")

        self._run(command, saved)

    @action("edit", "--unlock")
    def on_unlock(self) -> None:
        """Keep the book shown (its work and edition) by hand from now on."""
        locked = [s.record for s in self.sections if s.record.managed and len(s.record.ids) == 1]
        if not locked:
            return
        title = self.sections[0].record.heading
        if not self.view.confirm(
            f"Edit “{title}” by hand? Its details stop coming from the book providers"
            " for its ISBN, and you keep them yourself from now on."
        ):
            return

        def command(app: App) -> None:
            with app.write():
                for record in locked:
                    catalogue.edit(app, record.id, {}, unlock=True)

        self._run(command, lambda _res: self.view.show_message("Unlocked: edit it by hand"))

    @action("move", "--location")
    def on_move(self, record_id: str, location_id: str) -> None:
        record = self._section(record_id)
        if not record or record.locations is None or location_id == record.location:
            return
        ids = record.copy_ids
        self._change(
            ids,
            lambda app, i: catalogue.move(app, i, location_id),
            lambda res: (
                f"Moved {len(res)} to {res[0]['location']}"
                if len(res) > 1
                else f"Moved to {res[0]['location']}"
            ),
        )

    @action("remove")
    def on_remove(self, record_id: str | None = None) -> None:
        """Mark copies removed: the one shown, or those of every selected book."""
        if record_id is None:  # the Delete key: whatever copies the selection stands for
            record = next((s.record for s in reversed(self.sections) if s.record.removable), None)
        else:
            record = self._section(record_id)
        if not record or not record.removable or not record.copy_ids:
            return
        ids = record.copy_ids
        if len(ids) > 1:
            question = f"Mark the {_count(len(ids), 'copy')} of the selection as removed?"
            done = f"Removed {_count(len(ids), 'copy')}"
        else:
            title = self.sections[0].record.heading if record.entity == "copy" else record.heading
            question = f"Mark this copy of “{title}” as removed?"
            done = "Removed the copy"
        if self.view.confirm(question):
            self._change(ids, catalogue.remove, lambda _res: done)

    @action("set-visibility")
    def on_visibility(self, record_id: str, visibility: str) -> None:
        record = self._section(record_id)
        if record and visibility != record.visibility:
            self._change(
                record.ids,
                lambda app, i: catalogue.set_visibility(app, i, visibility),
                lambda _res: f"Visibility is now {visibility}",
            )

    @action("tag")
    def on_tag(self, record_id: str, spec: str) -> None:
        record, spec = self._section(record_id), spec.strip()
        if record and spec:
            what = (
                _count(len(record.ids), record.entity)
                if len(record.ids) > 1
                else f"the {record.entity}"
            )
            self._change(
                record.ids,
                lambda app, i: tags.tag(app, i, spec),
                lambda _res: f"Tagged {what} {spec}",
            )

    @action("untag")
    def on_untag(self, record_id: str, spec: str) -> None:
        record = self._section(record_id)
        if record:
            self._change(
                record.ids,
                lambda app, i: tags.untag(app, i, spec),
                lambda _res: f"Removed tag {spec}",
            )

    def _change(
        self,
        ids: list[str],
        change: Callable[[App], Any] | Callable[[App, str], Any],
        message: Callable[[list[Any]], str],
    ) -> None:
        """Change every record in one write: all of them, or none."""

        def command(app: App) -> list[Any]:
            with app.write():
                return [change(app, i) for i in ids]

        self._run(command, lambda res: self.view.show_message(message(res)))

    @action("authors merge")
    def on_merge_authors(self, ids: list[str]) -> None:
        self._merge("author", ids)

    @action("publishers merge")
    def on_merge_publishers(self, ids: list[str]) -> None:
        self._merge("publisher", ids)

    def _merge(self, entity: str, ids: list[str]) -> None:
        if len(ids) != 2:
            self.view.show_message(f"Select the two {entity}s that are the same.", error=True)
            return
        names = [catalogue.show(self.app, i)["name"] for i in ids]
        keep = self.view.choose("Which name should be kept? The other becomes an alias.", names)
        if keep is None:
            return
        kept, dropped = ids[keep], ids[1 - keep]

        def merged(_res: Any) -> None:
            self.view.show_message(f"Merged {names[1 - keep]} into {names[keep]}")

        self.selected, self.marked = kept, [kept]
        self._run(lambda app: catalogue.merge_entities(app, entity, kept, dropped), merged)
