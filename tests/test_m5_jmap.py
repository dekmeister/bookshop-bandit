"""M5: JMAP feed and notifier against an in-memory fake JMAP server."""

from __future__ import annotations

import json

import httpx
import pytest

from shelfcat_core import locations, reports, staging
from shelfcat_core.app import App
from shelfcat_core.feeds import process
from shelfcat_core.feeds.jmap import verify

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
        return {"list": [self.emails[i] for i in ids]}

    def Email_set(self, args, results):
        for jid, patch in (args.get("update") or {}).items():
            self.emails[jid]["mailboxIds"] = patch["mailboxIds"]
        created = {}
        for key, draft in (args.get("create") or {}).items():
            self.submitted.append(draft)
            created[key] = {"id": f"sent-{len(self.submitted)}"}
        return {"updated": {k: None for k in args.get("update") or {}}, "created": created}

    def Identity_get(self, args, results):
        return {"list": [{"id": "id1", "email": "books@example.com"}]}

    def EmailSubmission_set(self, args, results):
        return {"created": {"sub": {"id": "s1"}}}


@pytest.fixture
def japp(root, monkeypatch):
    monkeypatch.setenv("SHELFCAT_JMAP_TOKEN", "tok")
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
