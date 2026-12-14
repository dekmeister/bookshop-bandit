"""M1: CLI contract: --json everywhere, documented exit codes (SC-09)."""

from __future__ import annotations

import json

from bookshop_bandit_cli.main import app as typer_app
from bookshop_bandit_cli.main import main


def leaf_commands(typer_app):
    import typer.main

    def walk(cmd, prefix):
        subs = getattr(cmd, "commands", None)
        if subs:
            for name, sub in subs.items():
                yield from walk(sub, prefix + [name])
        else:
            yield " ".join(prefix)

    yield from walk(typer.main.get_command(typer_app), [])


def test_init_and_instance_show(tmp_path, capsys):
    target = tmp_path / "new"
    assert main(["init", "--slug", "office", "--instance", str(target), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] and out["instance"]["slug"] == "office"
    assert main(["--json", "--instance", str(target), "instance", "show"]) == 0
    assert json.loads(capsys.readouterr().out)["instance"]["id"] == out["instance"]["id"]


def test_exit_codes(cli):
    assert cli("locations", "add", "Attic/Study/Case 2")[0] == 0
    code, out = cli("add", "--isbn", "9781526622426", "--location", "Study/Case 2")
    assert code == 0 and out["item"]["status"] == "accepted"
    code, out = cli("add", "--isbn", "9781526622426", "--location", "Study/Case 2")
    assert (
        code == 3
        and out["item"]["status"] == "staged"
        and out["item"]["flags"] == ["POSSIBLE_DUPLICATE"]
    )
    code, out = cli("add", "--isbn", "9780000000002", "--location", "Study/Case 2")
    assert code == 3 and out["item"]["flags"] == ["NO_MATCH"]
    code, out = cli("add", "--isbn", "12345", "--location", "Study/Case 2")
    assert code == 2 and out["error"]["code"] == "USAGE"
    code, out = cli("add", "--isbn", "9780261102217", "--location", "Nowhere")
    assert code == 4
    code, _ = cli("no-such-command")
    assert code == 2
    code, out = cli("show", "nope")
    assert code == 4


def test_lock_held_exit_code(cli, root):
    from bookshop_bandit_core.db import Database

    holder = Database(root / "catalogue.sqlite")
    with holder.write():
        code, out = cli("locations", "add", "Attic")
    assert code == 6 and out["error"]["code"] == "LOCK_HELD"


def test_search_show_context_json(cli):
    cli("locations", "add", "Attic/Lounge")
    cli("add", "--isbn", "9780261102217", "--location", "Lounge")
    code, out = cli("search", "hobbit")
    assert code == 0 and out["results"][0]["number"] == 1
    wid = out["results"][0]["work_id"]
    code, out = cli("show", wid)
    assert out["entity"] == "work" and out["title"] == "The Hobbit"
    assert out["managed"] is True  # found by its ISBN
    code, out = cli("context")
    assert code == 0 and out["locations"][0]["name"] == "Attic" and out["counts"]["works"] == 1
    code, out = cli("edit", wid, "subtitle=There and Back Again")
    assert code == 2 and "--unlock" in out["error"]["message"]
    code, out = cli(
        "edit", wid, "--unlock", "first_published_year=1937", "subtitle=There and Back Again"
    )
    assert code == 0 and out["record"]["subtitle"] == "There and Back Again"
    assert out["record"]["managed"] is False
    code, out = cli("edit", wid, "language=eng")  # kept by hand now: no flag needed
    assert code == 0


def test_no_instance_is_not_found(tmp_path, capsys):
    assert main(["context", "--json", "--instance", str(tmp_path / "missing")]) == 4


def test_every_command_accepts_json_and_instance(cli):
    """Every leaf command parses --json/--instance; --help exits 0 for each."""
    leaves = list(leaf_commands(typer_app))
    assert len(leaves) > 20
    for leaf in leaves:
        code, _ = cli(*leaf.split(), "--help", as_json=True)
        assert code == 0, leaf


def test_export_import_cli(cli, tmp_path, capsys):
    cli("locations", "add", "Attic/Lounge")
    cli("add", "--isbn", "9780261102217", "--location", "Lounge")
    code, out = cli("export", "json", str(tmp_path / "e.json"))
    assert code == 0
    code, out = cli("import", "json", str(tmp_path / "e.json"), instance=tmp_path / "copy")
    assert code == 0 and out["rows"]["works"] == 1
