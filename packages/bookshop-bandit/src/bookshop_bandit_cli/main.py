"""bookshop-bandit CLI entry point.

``--json`` and ``--instance PATH`` are accepted anywhere on the command line,
so every command supports them. Exit codes: 0 ok, 2 usage error, 3 staged or
needs input, 4 not found, 5 provider/network failure, 6 lock held.
"""

from __future__ import annotations

import sys
import traceback
from pathlib import Path
from typing import Optional

import typer

from bookshop_bandit_core.errors import EXIT_ERROR, EXIT_USAGE, BookshopBanditError

from . import output
from .output import state

app = typer.Typer(
    name="bookshop-bandit",
    help="Agent-first catalogue of physical books. Every command takes --json and --instance PATH.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@app.callback()
def _root(
    json_: bool = typer.Option(False, "--json", help="Machine output on stdout; logs on stderr."),
    instance: Optional[Path] = typer.Option(None, "--instance", help="Instance directory."),
) -> None:
    """Global options are extracted before parsing; declared here for --help."""


def _register() -> None:
    from .commands import catalogue, data, instance as inst, tags_locations

    for mod in (inst, catalogue, tags_locations, data):
        mod.register(app)
    for name in ("staging", "publish", "feeds"):
        try:
            mod = __import__(f"bookshop_bandit_cli.commands.{name}", fromlist=["register"])
        except ModuleNotFoundError as e:
            if e.name != f"bookshop_bandit_cli.commands.{name}":
                raise
            continue
        mod.register(app)


_register()


def extract_globals(argv: list[str]) -> tuple[list[str], bool, Path | None]:
    out, as_json, instance = [], False, None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            out.extend(argv[i:])
            break
        if a == "--json":
            as_json = True
        elif a == "--instance":
            if i + 1 >= len(argv):
                raise typer.BadParameter("--instance needs a path")
            instance = Path(argv[i + 1])
            i += 1
        elif a.startswith("--instance="):
            instance = Path(a.split("=", 1)[1])
        else:
            out.append(a)
        i += 1
    return out, as_json, instance


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    output.reset()
    try:
        argv, state.json, state.instance = extract_globals(argv)
        rv = app(args=argv, prog_name="bookshop-bandit", standalone_mode=False)
        if isinstance(rv, int) and rv:
            return rv
        return state.exit_code
    except BookshopBanditError as e:
        output.emit_error(e.to_dict())
        return e.exit_code
    except typer.Exit as e:
        return e.exit_code
    except typer.TyperException as e:
        if type(e).__name__ == "NoArgsIsHelpError":  # bare group: show its help
            print(e.format_message())
            return EXIT_USAGE
        output.emit_error({"code": "USAGE", "message": e.format_message()})
        return e.exit_code if e.exit_code else EXIT_USAGE
    except typer.Abort:
        output.emit_error({"code": "ABORTED", "message": "aborted"})
        return EXIT_ERROR
    except Exception as e:  # noqa: BLE001 - last resort: an agent must still get JSON
        if not state.json:
            raise
        traceback.print_exc(file=sys.stderr)
        output.emit_error({"code": "INTERNAL", "message": f"{type(e).__name__}: {e}"})
        return EXIT_ERROR
    finally:
        output.reset()


if __name__ == "__main__":
    sys.exit(main())
