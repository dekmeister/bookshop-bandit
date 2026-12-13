"""The main window: wires views to presenters and polls for changes made elsewhere."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import QMainWindow, QTabWidget

from bookshop_bandit_core.app import App

from . import presenters, views
from .runner import QtRunner

POLL_MS = 3000


class MainWindow(QMainWindow):
    def __init__(self, app: App):
        super().__init__()
        self.app = app
        self.runner = QtRunner(app.root)
        self.shell = presenters.ShellPresenter(app, self)
        self.tabs = QTabWidget()
        self._working = False
        self._names = list(views.SCREENS)
        for name, (label, screen) in views.SCREENS.items():
            view = screen(self._status, self._busy)
            view.presenter = presenters.SCREENS[name](app, view, self.runner, self.shell)
            self.shell.screens[name] = view.presenter
            self.tabs.addTab(view, label)
        self.setCentralWidget(self.tabs)
        self.setWindowTitle(self.shell.title)
        self.resize(1200, 800)
        self.tabs.currentChanged.connect(lambda i: self.shell.activate(self._names[i]))
        self.shell.activate(self._names[0])
        QShortcut(QKeySequence("Ctrl+F"), self).activated.connect(self._find)
        QShortcut(QKeySequence("F5"), self).activated.connect(self.shell.reload)
        self.timer = QTimer(self, interval=POLL_MS)
        self.timer.timeout.connect(self.shell.tick)
        self.timer.start()

    def show_screen(self, name: str) -> None:
        self.tabs.setCurrentIndex(self._names.index(name))

    def _find(self) -> None:
        """Only the catalogue is searchable, so Ctrl+F goes there from any screen."""
        self.show_screen("catalogue")
        self.tabs.currentWidget().focus_search()

    def show_message(self, text: str, *, error: bool = False) -> None:
        self._status(text, error)

    def _status(self, text: str, error: bool) -> None:
        self.statusBar().setStyleSheet("color: #d93025; font-weight: bold" if error else "")
        self.statusBar().showMessage(text, 0 if error else 8000)

    def _busy(self, busy: bool) -> None:
        if busy == self._working:
            return
        self._working = busy
        if busy:
            self._status("Working…", False)
            QGuiApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)
        else:
            self.statusBar().clearMessage()
            QGuiApplication.restoreOverrideCursor()

    def closeEvent(self, event) -> None:
        self.timer.stop()
        self._busy(False)
        self.runner.close()
        self.app.close()
        super().closeEvent(event)
