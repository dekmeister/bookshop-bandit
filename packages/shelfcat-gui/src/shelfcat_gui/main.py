"""shelfcat-gui entry point."""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

from shelfcat_core.app import App
from shelfcat_core.errors import ShelfcatError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="shelfcat-gui", description="Review and edit a shelfcat catalogue on this computer."
    )
    parser.add_argument("--instance", type=Path, help="instance directory")
    args = parser.parse_args(argv)
    try:
        app = App.open(args.instance, source="gui")
    except ShelfcatError as e:
        print(f"error: {e.message}", file=sys.stderr)
        return e.exit_code

    from PySide6.QtWidgets import QApplication

    from .window import MainWindow

    signal.signal(signal.SIGINT, signal.SIG_DFL)  # Ctrl-C in the terminal closes the window
    qt = QApplication(sys.argv[:1])
    qt.setApplicationName("shelfcat")
    window = MainWindow(app)
    window.show()
    return qt.exec()


if __name__ == "__main__":
    sys.exit(main())
