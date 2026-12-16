from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from bookshop_bandit_core import instance as core_instance
from bookshop_bandit_core.app import App

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    """Never read the real ~/.config/bookshop-bandit or default instance."""
    monkeypatch.setenv("BOOKSHOP_BANDIT_CONFIG_DIR", str(tmp_path / "no-config"))
    monkeypatch.setenv("BOOKSHOP_BANDIT_INSTANCE", str(tmp_path / "no-instance"))
    monkeypatch.delenv("BOOKSHOP_BANDIT_ACTOR", raising=False)
    monkeypatch.setenv("BOOKSHOP_BANDIT_LOCK_TIMEOUT", "0.2")


def make_instance(root: Path, slug: str = "attic", config: str = "") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(FIXTURES / "books.json", root / "books.json")
    (root / "config.toml").write_text(
        # the privacy screen (vision/redact.py) is off unless a test turns it on
        '[vision.redact]\nmode = "off"\n\n[providers]\norder = ["fixture"]\nmin_interval = 0\n'
        + config,
        encoding="utf-8",
    )
    a = core_instance.init(root, slug)
    a.close()
    return root


@pytest.fixture
def root(tmp_path) -> Path:
    return make_instance(tmp_path / "inst")


@pytest.fixture
def app(root):
    a = App.open(root, actor="test")
    yield a
    a.close()


@pytest.fixture
def cli(root, capsys):
    from bookshop_bandit_cli.main import main

    def run(*args: str, instance: Path | None = None, as_json: bool = True):
        argv = [*args, "--instance", str(instance or root)]
        if as_json:
            argv.append("--json")
        code = main(argv)
        out = capsys.readouterr().out
        data = json.loads(out) if as_json and out.strip().startswith("{") else out
        return code, data

    return run
