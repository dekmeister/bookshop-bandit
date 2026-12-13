"""Photo screen: a shelf photo with its numbered regions, coloured by what became of each."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from bookshop_bandit_core import photos

from .base import Presenter, ScreenView, navigation


@dataclass
class PhotoRow:
    id: str
    title: str
    detail: str


@dataclass
class RegionShape:
    index: int
    quad: list[list[float]]  # in photo pixels
    state: str  # unread | open | accepted | rejected
    tip: str


@dataclass
class PhotoPage:
    id: str
    path: str
    width: int
    height: int
    regions: list[RegionShape]


class PhotoView(ScreenView, Protocol):
    def show_photos(self, rows: list[PhotoRow], selected: str | None) -> None: ...

    def show_photo(self, page: PhotoPage | None) -> None: ...


class PhotoPresenter(Presenter):
    reads = ("photos list", "photos show")

    def __init__(self, *args: Any):
        super().__init__(*args)
        self.photo_id: str | None = None
        self.photo: dict[str, Any] | None = None

    def refresh(self) -> None:
        rows = photos.list_photos(self.app)
        ids = [r["id"] for r in rows]
        if self.photo_id not in ids:
            self.photo_id = ids[0] if ids else None
        self.view.show_photos(
            [
                PhotoRow(
                    r["id"],
                    r["location"] or "No location",
                    f"{(r['taken_at'] or r['created'])[:10]} · {r['regions']} regions"
                    + (f" · {r['open']} to review" if r["open"] else ""),
                )
                for r in rows
            ],
            self.photo_id,
        )
        self._show()

    def _show(self) -> None:
        if not self.photo_id:
            self.photo = None
            self.view.show_photo(None)
            return
        self.photo = p = photos.show_photo(self.app, self.photo_id)
        self.view.show_photo(
            PhotoPage(
                id=p["id"],
                path=p["path"],
                width=p["width"],
                height=p["height"],
                regions=[
                    RegionShape(
                        r["index"],
                        r["quad"],
                        r["state"],
                        " · ".join(
                            x
                            for x in (f"{r['index']}: {r['state']}", r["ocr_text"], r["barcode"])
                            if x
                        ),
                    )
                    for r in p["regions"]
                ],
            )
        )

    @navigation
    def on_select(self, photo_id: str) -> None:
        self.photo_id = photo_id
        self.refresh()

    @navigation
    def on_region(self, index: int) -> None:
        """Open whatever the region became: the question waiting, or the catalogued copy."""
        region = next(r for r in self.photo["regions"] if r["index"] == index)
        waiting = [i for i in region["items"] if i["state"] in ("pending", "needs_input")]
        copies = [i["copy_id"] for i in region["items"] if i["copy_id"]]
        if waiting:
            self.shell.open_item(waiting[0]["id"])
        elif region["copy_id"] or copies:
            self.shell.open_record(region["copy_id"] or copies[0])
        elif region["state"] == "rejected":
            self.view.show_message(f"Region {index} was rejected.")
        else:
            self.view.show_message(f"Region {index} has not been read yet.")
