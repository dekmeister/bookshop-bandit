"""Stand-ins for the Qt side: views that record what they were shown, and a runner."""

from __future__ import annotations

from typing import Any

from bookshop_bandit_core.app import App


class FakeView:
    """Records every ``show_*`` call; questions are answered from attributes."""

    def __init__(self):
        self.shown: dict[str, tuple] = {}
        self.messages: list[tuple[str, bool]] = []
        self.questions: list[str] = []
        self.forms: list[dict[str, str]] = []
        self.yes = True
        self.text: str | None = None
        self.choice: int | None = 0
        self.form: dict[str, str] | None = None  # merged over the offered values
        self.comparisons: list[Any] = []
        self.compared: int | None = None  # the answer to a comparison: see ReviewView.compare
        self.unsaved = False
        self.busy = False
        self.focused = False

    def __getattr__(self, name: str) -> Any:
        if not name.startswith("show_"):
            raise AttributeError(name)

        def record(*args: Any, **_kw: Any) -> None:
            self.shown[name] = args

        return record

    def show_message(self, text: str, *, error: bool = False) -> None:
        self.messages.append((text, error))

    def set_busy(self, busy: bool) -> None:
        self.busy = busy

    def confirm(self, question: str) -> bool:
        self.questions.append(question)
        return self.yes

    def ask_text(self, question: str, initial: str = "") -> str | None:
        return self.text

    def choose(self, question: str, options: list[str]) -> int | None:
        return self.choice

    def compare(self, ask: Any) -> int | None:
        self.comparisons.append(ask)
        return self.compared

    def edit_form(self, title: str, values: dict[str, str]) -> dict[str, str] | None:
        self.forms.append(values)
        return None if self.form is None else {**values, **self.form}

    def has_unsaved_edits(self) -> bool:
        return self.unsaved

    def focus_location(self) -> None:
        self.focused = True

    @property
    def last(self) -> tuple[str, bool]:
        return self.messages[-1]


class SyncRunner:
    """Runs at once, but on its own connection like the real one. ``hold`` queues instead."""

    def __init__(self, app: App):
        self.app = app
        self.hold = False
        self.held: list[tuple] = []

    def submit(self, command, done, failed) -> None:
        self.held.append((command, done, failed))
        if not self.hold:
            self.release()

    def release(self) -> None:
        while self.held:
            command, done, failed = self.held.pop(0)
            try:
                result = command(self.app)
            except Exception as e:  # noqa: BLE001
                failed(e)
            else:
                done(result)
