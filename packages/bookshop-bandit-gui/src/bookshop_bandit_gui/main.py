"""bookshop-bandit-gui entry point."""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

from bookshop_bandit_core.app import App
from bookshop_bandit_core.errors import BookshopBanditError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bookshop-bandit-gui",
        description="Review and edit a bookshop-bandit catalogue on this computer.",
    )
    parser.add_argument("--instance", type=Path, help="instance directory")
    args = parser.parse_args(argv)
    try:
        app = App.open(args.instance, source="gui")
    except BookshopBanditError as e:
        print(f"error: {e.message}", file=sys.stderr)
        return e.exit_code

    from PySide6.QtWidgets import QApplication

    from .window import MainWindow

    signal.signal(signal.SIGINT, signal.SIG_DFL)  # Ctrl-C in the terminal closes the window
    qt = QApplication(sys.argv[:1])
    qt.setApplicationName("bookshop-bandit")
    window = MainWindow(app)
    window.show()
    return qt.exec()


if __name__ == "__main__":
    sys.exit(main())
