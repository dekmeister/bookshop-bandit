"""M6: the GUI's contract (SC-20): no Qt in presenters, and a CLI command for every action."""

from __future__ import annotations

import ast
import inspect
import subprocess
import sys
from pathlib import Path

import pytest
import typer.main

from bookshop_bandit_cli.main import app as typer_app
from bookshop_bandit_gui import presenters

PACKAGE = Path(presenters.__file__).parent.parent
PRESENTERS = list(presenters.SCREENS.values())


def commands() -> dict[str, set[str]]:
    """Every CLI leaf command with its option names."""
    out = {}

    def walk(cmd, prefix):
        subs = getattr(cmd, "commands", None)
        if subs:
            for name, sub in subs.items():
                walk(sub, [*prefix, name])
        else:
            out[" ".join(prefix)] = {o for p in cmd.params for o in p.opts}

    walk(typer.main.get_command(typer_app), [])
    return out


def events(cls):
    return {n: f for n, f in inspect.getmembers(cls, callable) if n.startswith("on_")}


@pytest.mark.parametrize("cls", PRESENTERS)
def test_every_action_has_a_cli_command(cls):
    available = commands()
    for command in cls.reads:
        assert command in available, f"{cls.__name__} shows data from '{command}'"
    for name, fn in events(cls).items():
        assert hasattr(fn, "cli"), f"{cls.__name__}.{name} is neither @action nor @navigation"
        if fn.cli:
            command, options = fn.cli
            assert command in available, f"{cls.__name__}.{name}: no command '{command}'"
            assert set(options) <= available[command], f"{cls.__name__}.{name}: {options}"


def test_navigation_cannot_run_commands():
    """Whatever a @navigation method reaches inside its class must not start a command."""
    for cls in PRESENTERS:
        tree = ast.parse(Path(inspect.getfile(cls)).read_text())
        body = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls.__name__)
        calls = {
            f.name: {
                n.func.attr
                for n in ast.walk(f)
                if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == "self"
            }
            for f in body.body
            if isinstance(f, ast.FunctionDef)
        }
        for name, fn in events(cls).items():
            if fn.cli is None:
                reached, todo = set(), [name]
                while todo:
                    step = todo.pop()
                    if step not in reached:
                        reached.add(step)
                        todo.extend(calls.get(step, ()))
                assert "_run" not in reached, f"{cls.__name__}.{name} is marked @navigation"


def test_views_reach_presenters_only_through_events():
    for path in (PACKAGE / "views").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                module = getattr(node, "module", "") or ""
                names = [module, *(a.name for a in node.names)]
                assert not any(n.startswith("bookshop_bandit_core") for n in names), path.name
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "presenter"
            ):
                assert node.attr.startswith("on_"), f"{path.name}: presenter.{node.attr}"


def test_presenters_and_core_run_without_qt():
    code = (
        "import sys; sys.modules['PySide6'] = None\n"
        "import bookshop_bandit_gui.presenters, bookshop_bandit_core.photos\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_gui_opens_no_listener():
    """SC-22: nothing in the package touches networking."""
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for n in names:
                assert n.split(".")[0] not in {"socket", "http", "asyncio"}, path.name
                assert "QtNetwork" not in n, path.name
