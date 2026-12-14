"""M3: policy, PublicSnapshot, JSON publisher, targets, opt-in push, leak test, fork."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from bookshop_bandit_core import catalogue as cat
from bookshop_bandit_core import instance as core_instance
from bookshop_bandit_core import locations, schemas, staging, tags
from bookshop_bandit_core.app import App
from bookshop_bandit_core.merge import merge
from bookshop_bandit_core.plugins import available
from bookshop_bandit_core.publish import service, snapshot
from bookshop_bandit_core.publish.service import publish

SENTINEL = "ZZSENTINEL"


@pytest.fixture
def pub(app):
    locations.add(app, "Attic/Study")
    for isbn in ("9781526622426", "9780261102217", "9780261102354"):
        cat.add_isbn(app, isbn, "Attic/Study")
    return app


def wid(app, isbn):
    return app.db.scalar("SELECT work_id FROM editions WHERE isbn13 = ?", (isbn,))


def eid(app, isbn):
    return app.db.scalar("SELECT id FROM editions WHERE isbn13 = ?", (isbn,))


def test_snapshot_default_policy(pub):
    s = snapshot.build(pub)
    assert schemas.errors("public/public.schema", s) == []
    assert s["instance"]["slug"] == "attic" and s["counts"]["works"] == 3
    hobbit = next(w for w in s["works"] if w["title"] == "The Hobbit")
    assert hobbit["editions"][0]["copy_count"] == 1
    assert "sites" not in hobbit["editions"][0]  # show_site defaults to false
    assert hobbit["authors"][0]["name"] == "J.R.R. Tolkien"
    assert hobbit["match_keys"]["isbn13"] == ["9780261102217"]
    assert hobbit["match_keys"]["title_author"] == "hobbit|j r r tolkien"
    text = json.dumps(s)
    assert "Attic/Study" not in text and "Study" not in text  # locations private


def test_parent_visibility_wins(pub):
    cat.set_visibility(pub, wid(pub, "9780261102217"), "private")
    cat.set_visibility(pub, eid(pub, "9781526622426"), "private")
    s = snapshot.build(pub)
    titles = [w["title"] for w in s["works"]]
    assert "The Hobbit" not in titles
    piranesi = next(w for w in s["works"] if w["title"] == "Piranesi")
    assert piranesi["editions"] == []  # work still published without its private edition
    assert piranesi["match_keys"]["isbn13"] == []


def test_private_author_omitted_and_not_keyed(pub):
    tolkien = pub.db.scalar("SELECT id FROM authors WHERE ol_author_key = 'OL26320A'")
    cat.set_visibility(pub, tolkien, "private")
    hobbit = next(w for w in snapshot.build(pub)["works"] if w["title"] == "The Hobbit")
    assert hobbit["authors"] == [] and "title_author" not in hobbit["match_keys"]


def test_tag_group_visibility_and_allow_list(root):
    (root / "policy.toml").write_text('[tag_groups]\nallow = ["genre"]\n')
    a = App.open(root)
    locations.add(a, "Attic/Study")
    r = cat.add_isbn(a, "9780261102217", "Attic/Study")
    tags.group_add(a, "genre", "work", visibility="public")
    tags.group_add(a, "shelfmark", "work", visibility="public")  # public but not allow-listed
    tags.group_add(a, "owner", "copy")  # private
    tags.tag(a, r["work_id"], "genre:fantasy")
    tags.tag(a, r["work_id"], "shelfmark:A1")
    tags.tag(a, r["copy_id"], "owner:alex")
    w = snapshot.build(a)["works"][0]
    assert w["tags"] == {"genre": ["fantasy"]}
    assert "alex" not in json.dumps(snapshot.build(a))
    a.close()


def test_policy_options(root):
    (root / "policy.toml").write_text(
        "[public]\ncopy_count = false\nformats = false\nshow_site = true\n"
    )
    a = App.open(root)
    locations.add(a, "Attic/Study")
    cat.add_isbn(a, "9780261102217", "Attic/Study")
    ed = snapshot.build(a)["works"][0]["editions"][0]
    assert "copy_count" not in ed and "format" not in ed and ed["sites"] == ["Attic"]
    a.close()


def test_new_columns_never_published(pub):
    pub.db.conn.execute("ALTER TABLE works ADD COLUMN secret TEXT")
    pub.db.conn.execute("UPDATE works SET secret = ?", (SENTINEL,))
    assert SENTINEL not in json.dumps(snapshot.build(pub))


def test_unconfigured_table_defaults_private(root):
    (root / "policy.toml").write_text('[tables]\nworks = "public"\n')
    a = App.open(root)
    # authors not configured in this file -> still public via the built-in default policy
    assert snapshot.Policy(a).default("authors") == "public"
    assert snapshot.Policy(a).default("unknown_table") == "private"
    a.close()


def test_json_publisher_and_preview_only_by_default(pub):
    res = publish(pub)
    out = res["outputs"][0]
    assert out["pushed"] is False and out["note"].startswith("no target")
    prev = Path(out["preview"])
    man = json.loads((prev / "manifest.json").read_text())
    data = (prev / "catalogue.json").read_bytes()
    assert man["files"][0]["sha256"] == hashlib.sha256(data).hexdigest()
    assert man["instance"]["id"] == pub.instance["id"]
    assert res["auto"] is False


def test_local_and_rsync_targets_and_diff(root, tmp_path):
    (root / "config.toml").write_text((root / "config.toml").read_text() + f"""
[[publish.outputs]]
name = "web"
format = "json"
target = "local:{tmp_path / 'web' / 'instances' / 'attic'}"

[[publish.outputs]]
name = "nfs"
format = "json"
target = "rsync:{tmp_path / 'nfs' / 'instances' / 'attic'}"
""")
    a = App.open(root)
    locations.add(a, "Attic/Study")
    cat.add_isbn(a, "9780261102217", "Attic/Study")
    res = publish(a)
    assert [o["pushed"] for o in res["outputs"]] == [True, True]
    assert res["outputs"][0]["diff"]["added"][0]["title"] == "The Hobbit"
    for d in ("web", "nfs"):
        published = tmp_path / d / "instances" / "attic"
        assert sorted(p.name for p in published.iterdir()) == ["catalogue.json", "manifest.json"]
    cat.add_isbn(a, "9781526622426", "Attic/Study")
    cat.edit(a, wid(a, "9780261102217"), {"subtitle": "There and Back Again"}, unlock=True)
    res = publish(a, output="web", push=False)
    d = res["outputs"][0]["diff"]
    assert [x["title"] for x in d["added"]] == ["Piranesi"] and d["changed"][0]["fields"] == [
        "subtitle"
    ]
    assert len(res["outputs"]) == 1 and res["outputs"][0]["pushed"] is False
    events = [
        r["action"] for r in a.db.all("SELECT action FROM events WHERE action = 'publish.push'")
    ]
    assert len(events) == 2
    a.close()


def make_sentinel_instance(root: Path) -> App:
    """Sentinel strings in every private field and row."""
    a = App.open(root)
    s = SENTINEL
    locations.add(a, f"{s}site/{s}room")
    pub_loc = f"{s}site/{s}room"
    r = cat.add_isbn(a, "9780261102217", pub_loc)  # public work
    cat.edit(a, r["copy_id"], {"notes": s, "condition": s, "shelf_position": s, "acquired": s})
    cat.edit(a, r["edition_id"], {"cover_url": "https://example.invalid/ok.jpg"}, unlock=True)
    a.db.conn.execute(
        "UPDATE editions SET provider_ids = ?", (json.dumps({"x": s}),)
    )  # unlisted column
    a.db.conn.execute("UPDATE authors SET aliases = ?", (json.dumps([s]),))
    a.db.conn.execute("UPDATE publishers SET aliases = ?", (json.dumps([s]),))
    # private work, private edition of a public work, private author, private series, private publisher
    p = cat.add_isbn(a, "9781526622426", pub_loc)
    cat.edit(a, p["work_id"], {"title": f"{s} private work", "subtitle": s}, unlock=True)
    cat.set_visibility(a, p["work_id"], "private")
    f = cat.add_isbn(a, "9780261102354", pub_loc)
    cat.edit(a, f["edition_id"], {"format": s, "cover_url": s}, unlock=True)
    cat.set_visibility(a, f["edition_id"], "private")
    series_id = a.db.scalar("SELECT series_id FROM works WHERE id = ?", (f["work_id"],))
    cat.edit(a, series_id, {"name": s})
    cat.set_visibility(a, series_id, "private")
    c = cat.add_isbn(a, "9780340822784", pub_loc)
    mitchell = a.db.scalar("SELECT author_id FROM work_authors WHERE work_id = ?", (c["work_id"],))
    cat.edit(a, mitchell, {"name": s})
    cat.set_visibility(a, mitchell, "private")
    pub_id = a.db.scalar(
        "SELECT publisher_id FROM edition_publishers WHERE edition_id = ?", (c["edition_id"],)
    )
    cat.edit(a, pub_id, {"name": s})
    cat.set_visibility(a, pub_id, "private")
    # a public publisher whose parent (imprint -> publisher) is private
    hobbit_pub = a.db.scalar(
        "SELECT publisher_id FROM edition_publishers WHERE edition_id = ?", (r["edition_id"],)
    )
    cat.edit(a, hobbit_pub, {"parent_id": pub_id})
    # tags: private group, and a public group that is not allow-listed
    tags.group_add(a, "owner", "copy")
    tags.tag(a, r["copy_id"], f"owner:{s}")
    tags.group_add(a, "notes", "work", visibility="public")
    tags.tag(a, r["work_id"], f"notes:{s}")
    tags.group_add(a, "secretgroup", "edition", visibility="private")
    tags.tag(a, r["edition_id"], f"secretgroup:{s}")
    # workflow tables
    staging.ingest(a, staging.IngestInput(title=s, notes=s, location=pub_loc))
    with a.write():
        a.log("test", "work", r["work_id"], {"x": s})
    return a


def test_leak_test_all_publishers(root, tmp_path):
    """Required in CI: no sentinel byte in any registered publisher's output."""
    a = make_sentinel_instance(root)
    (a.root / "policy.toml").write_text(
        '[tag_groups]\nallow = ["owner", "secretgroup"]\n[public]\nshow_site = false\n'
    )
    a.close()
    a = App.open(root)
    snap = snapshot.build(a)
    assert snap["counts"]["works"] >= 2  # the public content is really there
    names = sorted(available("bookshop_bandit.publishers"))
    assert "json" in names
    for name in names:
        out = {"name": f"leak-{name}", "format": name}
        preview, files = service.build_preview(a, snap, out)
        assert files
        for f in preview.rglob("*"):
            if f.is_file():
                assert SENTINEL.encode() not in f.read_bytes(), f"{name}: {f.name} leaked"
    a.close()


def test_fork_gets_new_identity_and_merges(pub, tmp_path):
    info = core_instance.fork(pub, tmp_path / "forked", "office")
    assert info["id"] != pub.instance["id"] and info["slug"] == "office"
    forked = App.open(tmp_path / "forked")
    assert forked.db.scalar("SELECT count(*) FROM works") == 3
    result = merge([snapshot.build(pub), snapshot.build(forked)])
    assert result["report"]["rejected"] == [] and len(result["works"]) == 3
    forked.close()


def test_copied_database_is_rejected_by_merge(pub, tmp_path):
    import shutil

    shutil.copytree(pub.root, tmp_path / "copy")
    copy = App.open(tmp_path / "copy")
    result = merge([snapshot.build(pub), snapshot.build(copy)])
    assert len(result["report"]["rejected"]) == 1
    copy.close()


def test_publish_cli(cli):
    cli("locations", "add", "Attic/Study")
    cli("add", "--isbn", "9780261102217", "--location", "Attic/Study")
    code, out = cli("publish", "--dry-run")
    assert code == 0 and out["outputs"][0]["diff"]["added"][0]["title"] == "The Hobbit"
