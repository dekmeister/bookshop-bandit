"""M5: JMAP feed and notifier against an in-memory fake JMAP server."""

from __future__ import annotations

import json

import httpx
import pytest

from bookshop_bandit_core import locations, reports, staging
from bookshop_bandit_core.app import App
from bookshop_bandit_core.errors import NotFound, UsageError
from bookshop_bandit_core.feeds import process, release
from bookshop_bandit_core.feeds.jmap import verify

ACCOUNT = "u1"
BOXES = [
    {"id": "mb-books", "name": "Books", "parentId": None, "role": None},
    {"id": "mb-attic", "name": "attic", "parentId": "mb-books", "role": None},
    {"id": "mb-done", "name": "processed", "parentId": "mb-books", "role": None},
    {"id": "mb-q", "name": "quarantine", "parentId": "mb-books", "role": None},
    {"id": "mb-sent", "name": "Sent", "parentId": None, "role": "sent"},
]


class FakeJmap:
    max_query = 500  # a server may return fewer ids than the limit asked for

    def __init__(self):
        self.emails: dict[str, dict] = {}
        self.blobs: dict[str, bytes] = {}
        self.submitted: list[dict] = []
        self.read_only = False
        self.refuse: set[str] = set()  # ids whose move is refused
        self.ignore: set[str] = set()  # ids whose move is accepted but not done
        self.downloaded: list[str] = []  # ids whose text was fetched
        self.sets = 0

    def add(
        self,
        jid,
        text,
        *,
        dmarc="pass",
        sender="alex@example.com",
        to="books+attic@example.com",
        in_reply_to=None,
        attachments=(),
    ):
        self.emails[jid] = {
            "id": jid,
            "messageId": [f"{jid}@mail.example.com"],
            "inReplyTo": in_reply_to,
            "references": None,
            "from": [{"email": sender}],
            "to": [{"email": to}],
            "subject": f"msg {jid}",
            "receivedAt": "2026-12-13T00:00:00Z",
            "mailboxIds": {"mb-attic": True},
            "header:Authentication-Results:asText:all": [
                f"mx.example.com; dkim=pass; spf=pass; dmarc={dmarc}"
            ],
            "textBody": [{"partId": "1"}],
            "bodyValues": {"1": {"value": text}},
            "attachments": [
                {"blobId": b, "name": n, "type": t, "size": len(d)} for b, n, t, d in attachments
            ],
        }
        for b, _n, _t, d in attachments:
            self.blobs[b] = d

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer tok"
        if request.url.path == "/jmap/session":
            return httpx.Response(
                200,
                json={
                    "apiUrl": "https://jmap.test/api",
                    "downloadUrl": "https://jmap.test/dl/{accountId}/{blobId}/{name}",
                    "accounts": {ACCOUNT: {"isReadOnly": self.read_only}},
                    "primaryAccounts": {"urn:ietf:params:jmap:mail": ACCOUNT},
                },
            )
        if request.url.path.startswith("/dl/"):
            return httpx.Response(200, content=self.blobs[request.url.path.split("/")[3]])
        body = json.loads(request.content)
        responses, results = [], {}
        for name, args, tag in body["methodCalls"]:
            out = getattr(self, name.replace("/", "_"))(args, results)
            results[tag] = (name, out)
            responses.append([name, out, tag])
        return httpx.Response(200, json={"methodResponses": responses})

    def Mailbox_get(self, args, results):
        return {"list": BOXES}

    def Email_query(self, args, results):
        box = args["filter"]["inMailbox"]
        ids = [j for j, e in self.emails.items() if box in e["mailboxIds"]]
        start = args.get("position", 0)
        return {"ids": ids[start : start + min(args["limit"], self.max_query)], "position": start}

    def Email_get(self, args, results):
        ids = args["ids"] if "ids" in args else results[args["#ids"]["resultOf"]][1]["ids"]
        if "textBody" in args["properties"]:
            self.downloaded += ids
        return {"list": [self.emails[i] for i in ids]}

    def Email_set(self, args, results):
        self.sets += 1
        refused = {}
        for jid, patch in (args.get("update") or {}).items():
            if jid in self.refuse:
                refused[jid] = {"type": "forbidden"}
            elif jid not in self.ignore:
                self.emails[jid]["mailboxIds"] = patch["mailboxIds"]
        created = {}
        for key, draft in (args.get("create") or {}).items():
            self.submitted.append(draft)
            created[key] = {"id": f"sent-{len(self.submitted)}"}
        updated = {k: None for k in args.get("update") or {} if k not in refused}
        return {"updated": updated, "notUpdated": refused or None, "created": created}

    def Identity_get(self, args, results):
        return {"list": [{"id": "id1", "email": "books@example.com"}]}

    def EmailSubmission_set(self, args, results):
        return {"created": {"sub": {"id": "s1"}}}


@pytest.fixture
def japp(root, monkeypatch):
    monkeypatch.setenv("BOOKSHOP_BANDIT_JMAP_TOKEN", "tok")
    (root / "config.toml").write_text((root / "config.toml").read_text() + """
[feeds.mail]
plugin = "jmap"
session_url = "https://jmap.test/jmap/session"
mailbox = "Books/attic"
processed_mailbox = "Books/processed"
quarantine_mailbox = "Books/quarantine"
senders = ["alex@example.com"]
default_location = "Attic/Study"

[notifiers.mail]
plugin = "jmap"
session_url = "https://jmap.test/jmap/session"
from = "books@example.com"
to = ["alex@example.com"]
""")
    a = App.open(root)
    server = FakeJmap()
    a.override("http.jmap", httpx.MockTransport(server.handle))
    a.server = server
    locations.add(a, "Attic/Study")
    yield a
    a.close()


def test_verify_rules():
    ok, checks, route = verify(
        ["x; dmarc=pass"],
        "alex@example.com",
        ["books+attic@example.com"],
        ["alex@example.com"],
        None,
    )
    assert ok and route == "attic"
    assert not verify(["x; dmarc=fail"], "alex@example.com", ["books@example.com"], [], None)[0]
    assert not verify(
        ["x; dmarc=pass"], "eve@example.com", ["books@example.com"], ["alex@example.com"], None
    )[0]
    assert not verify(["x; dmarc=pass"], "a@b.c", ["books+attic+wrong@b.c"], [], "s3cret")[0]
    assert verify(["x; dmarc=pass"], "a@b.c", ["books+attic+s3cret@b.c"], [], "s3cret")[0]


def test_fetch_process_and_move(japp):
    s = japp.server
    s.add("e1", "9780261102217")
    s.add("e2", "9781526622426", dmarc="fail")
    s.add("e3", "9780340822784", to="books+office@example.com")
    s.add("e4", "", attachments=[("b1", "isbns.txt", "text/plain", b"9781857988826\n")])
    res = process(japp)
    f = res["feeds"][0]
    assert (f["processed"], f["quarantined"], f["unrouted"]) == (2, 1, 1)
    assert s.emails["e1"]["mailboxIds"] == {"mb-done": True}
    assert s.emails["e2"]["mailboxIds"] == {"mb-q": True}
    assert s.emails["e3"]["mailboxIds"] == {"mb-attic": True}  # unrouted: left where it is
    assert japp.db.scalar("SELECT count(*) FROM copies") == 2
    again = process(japp)["feeds"][0]
    assert again["processed"] == 0 and again["skipped"] == 0
    assert again["held"] == 1  # e3 seen, still unrouted


@pytest.mark.parametrize("max_query", [500, 40])
def test_new_mail_found_behind_a_full_page_of_handled_mail(japp, max_query):
    """Handled mail stays in the feed mailbox when no other mailboxes are configured."""
    s = japp.server
    s.max_query = max_query
    del japp.config.data["feeds"]["mail"]["processed_mailbox"]
    del japp.config.data["feeds"]["mail"]["quarantine_mailbox"]
    for n in range(100):
        s.add(f"old{n}", "", dmarc="fail")
    process(japp)
    s.add("new", "9780261102217")
    assert process(japp)["feeds"][0]["processed"] == 1
    assert japp.db.scalar("SELECT count(*) FROM copies") == 1


def test_moving_mail_while_paging_skips_nothing(japp):
    s = japp.server
    for n in range(250):
        s.add(f"e{n}", "", dmarc="fail")
    assert process(japp)["feeds"][0]["quarantined"] == 250
    assert all(e["mailboxIds"] == {"mb-q": True} for e in s.emails.values())


def test_held_mail_says_why(japp, cli):
    """Quarantined and unrouted mail is shown with its reason, apart from processed mail."""
    s = japp.server
    del japp.config.data["feeds"]["mail"]["processed_mailbox"]
    del japp.config.data["feeds"]["mail"]["quarantine_mailbox"]
    s.add("ok", "9780261102217")
    s.add("eve", "9781526622426", sender="eve@example.com")
    s.add("forged", "", dmarc="fail")
    s.add("other", "", to="books+office@example.com")
    s.emails["eve"]["subject"] = "Books\n1. \x1b[2Jfake"
    plan = {p["message_id"]: p for p in process(japp, dry_run=True)["feeds"][0]["plan"]}
    assert plan["eve@mail.example.com"]["reason"] and not plan["ok@mail.example.com"]["reason"]
    assert japp.db.scalar("SELECT count(*) FROM feed_receipts") == 0

    first = process(japp)["feeds"][0]
    again = process(japp)["feeds"][0]
    assert (first["skipped"], first["held"]) == (0, 0)
    assert (again["skipped"], again["held"]) == (1, 3)
    assert first["messages"] == again["messages"]
    eve, forged, other = first["messages"]
    assert eve["status"] == "quarantined" and eve["sender"] == "eve@example.com"
    assert eve["subject"] == "Books 1. [2Jfake" and eve["received"].startswith("2026-12-13")
    assert eve["reason"] == "the sender is not on this feed's list of allowed senders"
    assert "DMARC" in forged["reason"] and "'fail'" in forged["reason"]
    assert other["status"] == "unrouted" and "'office'" in other["reason"]

    _, ctx = cli("context")
    assert ctx["held_mail"]["counts"] == {"quarantined": 2, "unrouted": 1}
    assert {m["message_id"] for m in ctx["held_mail"]["messages"]} == {
        m["message_id"] for m in first["messages"]
    }
    assert "eve@example.com" in cli("context", as_json=False)[1]

    report = reports.build(japp)
    assert report["subject"] == "Books: 1 added, 0 questions, 3 problems (attic)"
    assert "allowed senders" in report["body"]
    assert "{" not in report["body"] and "repeated failures" not in report["body"]


def _acked(japp):
    return {
        r["message_id"].split("@")[0]: r["acked"]
        for r in japp.db.all("SELECT message_id, acked FROM feed_receipts")
    }


@pytest.mark.parametrize("cause", ["missing folder", "read-only token"])
def test_impossible_moves_do_not_stop_the_run(japp, cause):
    s, cfg = japp.server, japp.config.data["feeds"]["mail"]
    if cause == "missing folder":
        cfg["processed_mailbox"] = cfg["quarantine_mailbox"] = "Books/nope"
    else:
        s.read_only = True
    s.add("e1", "9780261102217")
    s.add("e2", "", dmarc="fail")
    s.add("e3", "9781526622426")
    f = process(japp)["feeds"][0]
    assert (f["processed"], f["quarantined"]) == (2, 1)
    (warning,) = f["warnings"]
    assert warning.startswith("3 handled messages could not be moved")
    assert ("not found" if cause == "missing folder" else "read-only") in warning
    assert _acked(japp) == {"e1": 0, "e2": 0, "e3": 0} and s.sets == 0
    event = japp.db.one("SELECT data FROM events WHERE action = 'feed.ack_failed'")
    assert all(f"{m}@mail.example.com" in event["data"] for m in ("e1", "e2", "e3"))

    before = [r["updated"] for r in japp.db.all("SELECT updated FROM feed_receipts")]
    s.read_only = False
    cfg["processed_mailbox"], cfg["quarantine_mailbox"] = "Books/processed", "Books/quarantine"
    f = process(japp)["feeds"][0]  # moved once it is possible, and not handled again
    assert f["warnings"] == [] and f["processed"] == 0
    assert s.emails["e1"]["mailboxIds"] == {"mb-done": True}
    assert s.emails["e2"]["mailboxIds"] == {"mb-q": True}
    assert set(_acked(japp).values()) == {1}
    assert japp.db.scalar("SELECT count(*) FROM copies") == 2
    assert [r["updated"] for r in japp.db.all("SELECT updated FROM feed_receipts")] == before


def test_moves_are_verified(japp):
    s = japp.server
    for jid in ("refused", "ignored", "fine"):
        s.add(jid, "")
    s.refuse, s.ignore = {"refused"}, {"ignored"}
    f = process(japp)["feeds"][0]
    assert f["processed"] == 3 and len(f["warnings"]) == 2
    assert _acked(japp) == {"refused": 0, "ignored": 0, "fine": 1}
    s.refuse = s.ignore = set()
    assert process(japp)["feeds"][0]["warnings"] == []
    assert set(_acked(japp).values()) == {1}


def test_release_survives_a_failed_move(japp):
    s = japp.server
    s.read_only = True
    s.add("e1", "9780261102217", sender="sam@example.com")
    process(japp)
    japp.config.data["feeds"]["mail"]["senders"].append("sam@example.com")
    res = release(japp, "e1@mail.example.com")
    assert res["released"] and "read-only" in res["warnings"][0]


def test_handled_mail_is_not_downloaded_again(japp):
    """With a read-only token, mail stays in the folder until a person deletes it."""
    s = japp.server
    s.read_only = True
    for key in ("processed_mailbox", "quarantine_mailbox"):
        del japp.config.data["feeds"]["mail"][key]
    s.add("e1", "9780261102217")
    s.add("e2", "", dmarc="fail")
    assert process(japp)["feeds"][0]["warnings"] == []
    s.downloaded.clear()
    s.add("e3", "9781526622426")
    s.add("e3-copy", "9781526622426")  # the same message twice in the folder
    s.emails["e3-copy"]["messageId"] = s.emails["e3"]["messageId"]
    f = process(japp)["feeds"][0]
    assert s.downloaded == ["e3"]
    assert (f["processed"], f["skipped"], f["held"]) == (1, 1, 1)
    assert f["messages"][0]["message_id"] == "e2@mail.example.com"

    old = s.emails.pop("e1")  # deleted by hand, then restored
    assert process(japp)["feeds"][0]["skipped"] == 1
    s.emails["e1"] = old
    assert process(japp)["feeds"][0]["processed"] == 0
    assert s.downloaded == ["e3"] and s.sets == 0
    assert japp.db.scalar("SELECT count(*) FROM copies") == 2


@pytest.mark.parametrize("moved", [True, False])
def test_release_after_config_change(japp, moved):
    s, cfg = japp.server, japp.config.data["feeds"]["mail"]
    if not moved:
        del cfg["quarantine_mailbox"]
    for n in range(120):  # the message is not on the first page
        s.add(f"junk{n}", "", dmarc="fail")
    s.add("e1", "9780261102217", sender="sam@example.com")
    process(japp)
    assert s.emails["e1"]["mailboxIds"] == {"mb-q" if moved else "mb-attic": True}
    receipt = dict(japp.db.one("SELECT * FROM feed_receipts WHERE sender LIKE 'sam@%'"))

    res = release(japp, "e1@mail.example.com")  # still not allowed: stays held, reason current
    assert res["released"] is False and "allowed senders" in res["message"]["reason"]
    after = dict(japp.db.one("SELECT * FROM feed_receipts WHERE sender LIKE 'sam@%'"))
    assert after["status"] == "quarantined" and res["message"]["would_pass"] is False
    assert after["updated"] == receipt["updated"]  # not a new problem for reports
    assert japp.db.scalar("SELECT count(*) FROM ingest_items") == 0

    cfg["senders"].append("sam@example.com")
    res = release(japp, "e1@mail.example.com")
    assert res["released"] is True and len(res["item_ids"]) == 1
    assert s.emails["e1"]["mailboxIds"] == {"mb-done": True}
    assert japp.db.scalar("SELECT count(*) FROM copies") == 1
    with pytest.raises(UsageError, match="processed, not quarantined"):
        release(japp, "e1@mail.example.com")
    assert japp.db.scalar("SELECT count(*) FROM copies") == 1
    others = "SELECT count(*) FROM feed_receipts WHERE status = 'quarantined'"
    assert japp.db.scalar(others) == 120


def test_release_checks_everything_again(japp):
    """A sender that is now allowed does not excuse a failed DMARC check or a wrong route."""
    s = japp.server
    s.add("forged", "9780261102217", sender="sam@example.com", dmarc="fail")
    s.add("other", "", sender="sam@example.com")
    process(japp)
    japp.config.data["feeds"]["mail"]["senders"].append("sam@example.com")
    res = release(japp, "forged@mail.example.com")
    assert not res["released"] and "DMARC" in res["message"]["reason"]
    s.emails["other"]["to"] = [{"email": "books+office@example.com"}]
    res = release(japp, "other@mail.example.com")
    assert not res["released"] and "'office'" in res["message"]["reason"]
    assert japp.db.scalar("SELECT count(*) FROM ingest_items") == 0


def test_release_failure_stays_quarantined_and_can_be_retried(japp, monkeypatch):
    s = japp.server
    s.add("e1", "9780261102217\n9781526622426", sender="sam@example.com")
    process(japp)
    japp.config.data["feeds"]["mail"]["senders"].append("sam@example.com")
    real, calls = staging.ingest, []

    def flaky(app, item):
        calls.append(item)
        if len(calls) == 2:
            raise OSError("disk full")
        return real(app, item)

    monkeypatch.setattr(staging, "ingest", flaky)
    res = release(japp, "e1@mail.example.com")
    assert not res["released"] and res["message"]["status"] == "quarantined"
    assert "disk full" in res["message"]["reason"]
    assert release(japp, "e1@mail.example.com")["released"]
    assert japp.db.scalar("SELECT count(*) FROM copies") == 2


def test_release_needs_a_message_that_can_be_found(japp):
    with pytest.raises(NotFound):
        release(japp, "never-seen@mail.example.com")
    japp.server.add("e1", "", dmarc="fail")
    process(japp)
    japp.server.emails["e1"]["mailboxIds"] = {"mb-sent": True}  # moved elsewhere by a person
    with pytest.raises(NotFound, match="no longer"):
        release(japp, "e1@mail.example.com")


def test_notifier_and_threaded_reply(japp):
    item = staging.ingest(
        japp, staging.IngestInput(isbn="9780261102217")
    )  # no location: a question
    japp.config.data["feeds"]["mail"]["default_location"] = None
    res = reports.send(japp, "mail")
    sent = japp.server.submitted[0]
    assert (
        res["sent"]
        and sent["subject"].startswith("Books:")
        and "1. " in sent["bodyValues"]["body"]["value"]
    )
    mid = sent["messageId"][0]
    japp.server.add("r1", "1 skip", in_reply_to=[mid])
    process(japp)
    assert staging.view(japp, item["id"])["status"] == "rejected"


def test_held_reason_is_rechecked_after_a_config_change(japp, cli):
    """C1: allowing a sender updates the held message's reason, wherever it is now, without
    releasing it, making it a new problem for reports, or downloading it on every run."""
    s = japp.server
    s.add("e1", "9780261102217", sender="sam@example.com")
    process(japp)
    before = dict(japp.db.one("SELECT * FROM feed_receipts"))
    s.downloaded.clear()
    assert process(japp)["feeds"][0]["rechecked"] == [] and s.downloaded == []

    japp.config.data["feeds"]["mail"]["senders"].append("sam@example.com")
    assert process(japp, dry_run=True)["feeds"][0]["rechecked"][0]["would_pass"] is True
    assert dict(japp.db.one("SELECT * FROM feed_receipts")) == before  # dry run: nothing stored
    (msg,) = process(japp)["feeds"][0]["rechecked"]
    assert msg["would_pass"] is True and "can be released" in msg["reason"]
    after = dict(japp.db.one("SELECT * FROM feed_receipts"))
    assert after["status"] == "quarantined" and after["updated"] == before["updated"]
    assert japp.db.scalar("SELECT count(*) FROM copies") == 0
    (held,) = cli("context")[1]["held_mail"]["messages"]
    assert held["would_pass"] is True and held["checked"]

    s.downloaded.clear()
    assert process(japp)["feeds"][0]["rechecked"] == [] and s.downloaded == []
    assert release(japp, "e1@mail.example.com")["released"]


def test_dismissed_mail_is_not_listed(japp, cli):
    """C2: a dismissed message leaves context and reports; it can be listed again."""
    japp.server.add("e1", "", sender="eve@example.com")
    process(japp)
    assert cli("context")[1]["held_mail"]["counts"] == {"quarantined": 1}
    code, out = cli("feeds", "dismiss", "e1@mail.example.com")
    assert code == 0 and out["dismissed"] is True
    held = cli("context")[1]["held_mail"]
    assert held == {"counts": {}, "messages": []}
    assert "problem" not in reports.build(japp)["subject"]
    assert process(japp)["feeds"][0]["rechecked"] == []

    cli("feeds", "dismiss", "e1@mail.example.com", "--undo")
    assert cli("context")[1]["held_mail"]["counts"] == {"quarantined": 1}
    with pytest.raises(NotFound):
        from bookshop_bandit_core.feeds import dismiss

        dismiss(japp, "nope@mail.example.com")
