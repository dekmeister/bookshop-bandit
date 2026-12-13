"""Publish preview: what the next snapshot adds, changes and removes. It never pushes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from bookshop_bandit_core.publish.service import publish

from .base import Presenter, ScreenView, action


@dataclass
class OutputDiff:
    name: str
    added: list[str]
    changed: list[str]
    removed: list[str]
    folder: str


class PublishView(ScreenView, Protocol):
    def show_summary(self, text: str) -> None: ...

    def show_outputs(self, outputs: list[OutputDiff]) -> None: ...


def _title(work: dict[str, Any]) -> str:
    return work.get("title") or "untitled"


class PublishPresenter(Presenter):
    def __init__(self, *args: Any):
        super().__init__(*args)
        self._built = False

    def refresh(self) -> None:
        """Building renders every output, so after the first time it waits to be asked."""
        if not self._built:
            self.on_build()
        else:
            self.view.show_summary("The catalogue has changed since this preview was built.")

    def _redraw(self) -> None:
        """Building changes no records, so there is nothing to re-read afterwards."""

    @action("publish", "--dry-run", "--diff")
    def on_build(self) -> None:
        self._seen = self.app.events_position()
        self._run(lambda app: publish(app, push=False), self._show)

    def _show(self, res: dict[str, Any]) -> None:
        self._built = True
        counts = res["counts"]
        self.view.show_summary(
            f"{counts['works']} public works, {counts['editions']} editions."
            " Nothing has been pushed; publish with `bookshop-bandit publish`."
        )
        self.view.show_outputs(
            [
                OutputDiff(
                    name=f"{o['name']} ({o['format']})",
                    added=[_title(w) for w in o["diff"]["added"]],
                    changed=[
                        f"{_title(w)}: {', '.join(w['fields'])}" for w in o["diff"]["changed"]
                    ],
                    removed=[_title(w) for w in o["diff"]["removed"]],
                    folder=o["preview"],
                )
                for o in res["outputs"]
            ]
        )
