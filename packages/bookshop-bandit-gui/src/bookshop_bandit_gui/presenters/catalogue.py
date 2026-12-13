"""Catalogue: browse and edit works, editions and copies; merge authors and publishers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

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


@dataclass
class Field:
    name: str
    label: str
    value: str
    choices: tuple[str, ...] = ()
    long: bool = False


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
    locations: list[tuple[str, str]] | None = None  # (id, path), for copies
    ids: list[str] = field(default_factory=list)  # what changes apply to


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

    def show_record(self, record: Record | None, *, fresh: bool = False) -> None:
        """Redraw the form. Unless ``fresh``, the record already shown keeps what the user
        has typed (``keep_typed``), so polling never loses an edit in progress."""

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
REMOVAL_ORDER = {"copy": 0, "edition": 1, "work": 2}  # children before what holds them


def _count(number: int, entity: str) -> str:
    return f"{number} {PLURALS.get(entity, entity + 's')}"


def _join(*parts: Any) -> str:
    return ", ".join(str(p) for p in parts if p)


def _work_node(w: dict[str, Any]) -> Node:
    return Node(
        w["work_id"],
        w["title"],
        _join(*w["authors"], w["first_published_year"]),
        [
            Node(
                e["id"],
                _join(e["year"], e["format"], *e["publishers"]) or "Edition",
                e["isbn13"] or "no ISBN",
                [Node(c["id"], c["location"] or "No location", c["status"]) for c in e["copies"]],
            )
            for e in w["editions"]
        ],
    )


class CataloguePresenter(Presenter):
    reads = ("search", "show", "authors list", "publishers list")

    def __init__(self, *args: Any):
        super().__init__(*args)
        self.kind = "work"
        self.query = ""
        self.selected: str | None = None  # the row with the focus
        self.marked: list[str] = []  # every highlighted row
        self.record: Record | None = None

    # -- drawing -------------------------------------------------------------------------
    def refresh(self) -> None:
        self.view.show_list(
            self.kind, self.query, self._nodes(), self.selected, selected=list(self.marked)
        )
        self._show_record()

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

    def _show_record(self, *, fresh: bool = False) -> None:
        self.record = None
        found = []
        for entity_id in self.marked:
            try:
                found.append(self._record(entity_id))
            except NotFound:  # removed or merged, here or by another process
                pass
        self.marked = [r.id for r in found]
        if self.selected not in self.marked and len(found) < 2:
            self.selected = self.marked[0] if found else None
        if found:
            self.record = found[0] if len(found) == 1 else self._selection(found)
        self.view.show_record(self.record, fresh=fresh)

    def _selection(self, records: list[Record]) -> Record:
        """Several records as one: what can be changed about all of them together."""
        kinds = {r.entity for r in records}
        entity = kinds.pop() if len(kinds) == 1 else "record"
        same_kind = entity != "record"
        visibility = {r.visibility for r in records}
        places = {r.location for r in records}
        return Record(
            id="+".join(sorted(r.id for r in records)),
            entity=entity,
            heading=f"{_count(len(records), entity)} selected",
            fields=[],
            visibility=visibility.pop() if len(visibility) == 1 else "",
            tags=sorted({t for r in records for t in r.tags}) if same_kind else [],
            tag_choices=records[0].tag_choices if same_kind else [],
            taggable=same_kind and records[0].taggable,
            removable=all(r.removable for r in records),
            location=places.pop() if len(places) == 1 else None,
            locations=records[0].locations if entity == "copy" else None,
            ids=[r.id for r in records],
        )

    def _record(self, entity_id: str) -> Record:
        r = catalogue.show(self.app, entity_id)
        entity = r["entity"]
        is_copy = entity == "copy"
        places = [(x["id"], x["path"]) for x in locations.flat(self.app)] if is_copy else None
        taggable = entity in tags.APPLIES_TO
        return Record(
            id=entity_id,
            entity=entity,
            heading=r.get("title") or r.get("name") or r["work"]["title"],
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
            removable=taggable,
            location=r.get("location_id") if is_copy else None,
            locations=places,
            ids=[entity_id],
        )

    # -- navigation ------------------------------------------------------------------------
    @navigation
    def on_kind(self, kind: str) -> None:
        if kind != self.kind and self._may_leave():
            self.kind, self.query, self.selected, self.marked = kind, "", None, []
            self._show_record()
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
            self._show_record()
        else:
            self.refresh()  # puts the highlight back on the record being edited

    @navigation
    def on_open(self, entity_id: str) -> None:
        """Jump here from another screen: list the record's work and select the record."""
        if not self._may_leave():
            return
        r = catalogue.show(self.app, entity_id)
        self.kind = "work"
        self.query = r["work"]["title"] if "work" in r else r["title"]
        self.selected, self.marked = entity_id, [entity_id]
        self._show_record()
        self.refresh()

    def _may_leave(self) -> bool:
        return not self.view.has_unsaved_edits() or self.view.confirm("Discard unsaved changes?")

    # -- changes ---------------------------------------------------------------------------
    @action("edit")
    def on_save(self, values: dict[str, str]) -> None:
        record = self.record
        if not record:
            return
        before = {f.name: f.value for f in record.fields}
        changed = {k: v for k, v in values.items() if v != before[k]}
        if not changed:
            self.view.show_message("Nothing to save.")
            return

        def saved(_res: Any) -> None:
            if self.selected == record.id:
                self._show_record(fresh=True)  # shows values as stored, e.g. a tidied ISBN
            labels = [f.label for f in record.fields if f.name in changed]
            self.view.show_message(f"Saved: {_join(*labels)}")

        self._run(lambda app: catalogue.edit(app, record.id, changed), saved)

    @action("move", "--location")
    def on_move(self, location_id: str) -> None:
        record = self.record
        if record and record.locations is not None and location_id != record.location:
            many = len(record.ids) > 1
            self._change(
                record.ids,
                lambda app, i: catalogue.move(app, i, location_id),
                lambda res: (
                    f"Moved {len(res)} to {res[0]['location']}"
                    if many
                    else f"Moved to {res[0]['location']}"
                ),
            )

    @action("remove")
    def on_remove(self) -> None:
        record = self.record
        if not record or not record.removable:
            return
        ids = record.ids
        if len(ids) > 1:
            question = (
                f"Remove the {_count(len(ids), record.entity)} selected? Copies are marked"
                " removed; editions and works are deleted."
            )
            done = f"Removed {_count(len(ids), record.entity)}"
        else:
            question = (
                f"Mark this copy of “{record.heading}” as removed?"
                if record.entity == "copy"
                else f"Delete this {record.entity} of “{record.heading}” from the catalogue?"
            )
            done = f"Removed the {record.entity}"
        if self.view.confirm(question):
            order = sorted(ids, key=lambda i: REMOVAL_ORDER[catalogue.show(self.app, i)["entity"]])
            self._change(order, catalogue.remove, lambda _res: done)

    @action("set-visibility")
    def on_visibility(self, visibility: str) -> None:
        record = self.record
        if record and visibility != record.visibility:
            self._change(
                record.ids,
                lambda app, i: catalogue.set_visibility(app, i, visibility),
                lambda _res: f"Visibility is now {visibility}",
            )

    @action("tag")
    def on_tag(self, spec: str) -> None:
        record, spec = self.record, spec.strip()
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
    def on_untag(self, spec: str) -> None:
        record = self.record
        if record:
            self._change(
                record.ids,
                lambda app, i: tags.untag(app, i, spec),
                lambda _res: f"Removed tag {spec}",
            )

    def _change(
        self,
        ids: list[str],
        change: Callable[[App, str], Any],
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
