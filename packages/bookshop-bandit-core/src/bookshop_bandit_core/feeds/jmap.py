"""JMAP (Fastmail) feed and notifier.

Feed: ``Email/query`` on the instance mailbox, ``Email/get`` plus blob download
for attachments, ``Email/set`` to move processed mail. Notifier:
``EmailSubmission/set``. The API token needs mail scope only, and the feed works
with a read-only one: leave the ``*_mailbox`` settings below unset and mail stays
where it is. Receipts in the database, not folders, say what has been handled.

Sender authenticity: DMARC pass in Authentication-Results, sender on the
allow-list (if one is configured), and the secret token in the plus-address
(if one is configured): books+<slug>+<token>@example.com.

Config (config.toml):

    [feeds.mail]
    plugin = "jmap"
    mailbox = "Books/attic"          # filed here by a mail rule
    processed_mailbox = "Books/processed"    # optional, needs write access
    quarantine_mailbox = "Books/quarantine"  # optional, needs write access
    senders = ["alex@example.com"]
    require_route = false
    default_location = "Attic/Study"

    [notifiers.mail]
    plugin = "jmap"
    from = "books@example.com"
    to = ["alex@example.com"]

Secrets: BOOKSHOP_BANDIT_JMAP_TOKEN (or ``jmap.token`` in secrets.toml); optional
plus-address token ``feeds.<name>.token``.
"""

from __future__ import annotations

import hmac
import re
from typing import Any, Iterable

import httpx

from ..errors import ProviderError, UsageError
from ..providers.http import user_agent
from .base import Attachment, Envelope, Report

SESSION_URL = "https://api.fastmail.com/jmap/session"
CORE = "urn:ietf:params:jmap:core"
MAIL = "urn:ietf:params:jmap:mail"
SUBMISSION = "urn:ietf:params:jmap:submission"
PAGE = 100
PROPERTIES = [
    "id",
    "messageId",
    "inReplyTo",
    "references",
    "from",
    "to",
    "subject",
    "receivedAt",
    "header:Authentication-Results:asText:all",
    "textBody",
    "bodyValues",
    "attachments",
]


class JmapClient:
    def __init__(self, app, cfg: dict[str, Any]):
        token = app.config.secret("jmap.token")
        if not token:
            raise UsageError(
                "JMAP needs an API token: set BOOKSHOP_BANDIT_JMAP_TOKEN or jmap.token in secrets.toml"
            )
        self.http = httpx.Client(
            timeout=60,
            transport=app.overridden("http.jmap"),
            headers={"Authorization": f"Bearer {token}", "User-Agent": user_agent()},
        )
        self.session_url = cfg.get("session_url", SESSION_URL)
        self._session: dict[str, Any] | None = None

    @property
    def session(self) -> dict[str, Any]:
        if self._session is None:
            r = self.http.get(self.session_url)
            if r.status_code != 200:
                raise ProviderError(f"JMAP session failed: HTTP {r.status_code}")
            self._session = r.json()
        return self._session

    @property
    def account(self) -> str:
        return self.session["primaryAccounts"][MAIL]

    def call(
        self, calls: list[list[Any]], using: tuple[str, ...] = (CORE, MAIL)
    ) -> list[list[Any]]:
        r = self.http.post(
            self.session["apiUrl"], json={"using": list(using), "methodCalls": calls}
        )
        if r.status_code != 200:
            raise ProviderError(f"JMAP call failed: HTTP {r.status_code}")
        responses = r.json()["methodResponses"]
        for name, body, _tag in responses:
            if name == "error":
                raise ProviderError(f"JMAP error: {body.get('type')} {body.get('description', '')}")
        return responses

    def download(self, blob_id: str, name: str, mime: str) -> bytes:
        url = self.session["downloadUrl"].format(
            accountId=self.account, blobId=blob_id, name=name, type=mime
        )
        r = self.http.get(url)
        if r.status_code != 200:
            raise ProviderError(f"JMAP download failed: HTTP {r.status_code}")
        return r.content

    def mailbox_ids(self) -> dict[str, str]:
        res = self.call(
            [
                [
                    "Mailbox/get",
                    {"accountId": self.account, "properties": ["name", "parentId", "role"]},
                    "m",
                ]
            ]
        )
        boxes = res[0][1]["list"]
        by_id = {b["id"]: b for b in boxes}

        def path(b):
            parts = [b["name"]]
            while b.get("parentId"):
                b = by_id[b["parentId"]]
                parts.append(b["name"])
            return "/".join(reversed(parts))

        out = {path(b): b["id"] for b in boxes}
        for b in boxes:
            if b.get("role"):
                out[f"role:{b['role']}"] = b["id"]
        return out


_DMARC = re.compile(r"\bdmarc=(\w+)", re.I)
_PLUS = re.compile(r"^[^+@]+\+([a-z0-9-]+)(?:\+([^@]+))?@", re.I)


def verify(
    auth_results: list[str], sender: str, to_addrs: list[str], senders: list[str], token: str | None
) -> tuple[bool, dict[str, Any], str | None]:
    dmarc = None
    for h in auth_results:
        m = _DMARC.search(h or "")
        if m:
            dmarc = m.group(1).lower()
            break
    route, given = None, None
    for addr in to_addrs:
        m = _PLUS.match(addr or "")
        if m:
            route, given = m.group(1).lower(), m.group(2)
            break
    checks = {
        "dmarc": dmarc,
        "sender_allowed": (not senders) or sender.lower() in {s.lower() for s in senders},
        "token_ok": (token is None) or (given is not None and hmac.compare_digest(given, token)),
    }
    ok = dmarc == "pass" and checks["sender_allowed"] and checks["token_ok"]
    return ok, checks, route


def _message_id(email: dict[str, Any]) -> str:
    return (email.get("messageId") or [email["id"]])[0]


class JmapFeed:
    capabilities = {"attachments", "routing", "threading"}

    def __init__(self, app, name: str, cfg: dict[str, Any]):
        self.name = name
        self.cfg = cfg
        self.client = JmapClient(app, cfg)
        self.token = app.config.secret(f"feeds.{name}.token")
        self.cursor: str | None = None
        self._boxes: dict[str, str] | None = None
        self._jmap_ids: dict[str, str] = {}

    def _box(self, key: str) -> str | None:
        if self._boxes is None:
            self._boxes = self.client.mailbox_ids()
        path = self.cfg.get(key)
        if not path:
            return None
        if path not in self._boxes:
            raise UsageError(f"JMAP mailbox '{path}' not found")
        return self._boxes[path]

    def fetch(self, cursor: str | None) -> Iterable[Envelope]:
        return self.get(self.message_ids())  # no cursor: receipts say what has been handled

    def message_ids(self) -> list[str]:
        """The Message-ID of everything in the feed mailbox, without downloading the mail."""
        inbox = self._box("mailbox")
        if not inbox:
            raise UsageError(f"feed {self.name}: set mailbox")
        self._jmap_ids = self._scan(inbox)
        return list(self._jmap_ids)

    def get(self, message_ids: list[str]) -> Iterable[Envelope]:
        ids = [self._jmap_ids[m] for m in message_ids]
        for email in self._get(ids, PROPERTIES):
            yield self._envelope(email)

    def find(self, message_id: str) -> Envelope | None:
        """One message, from the feed mailbox or the quarantine mailbox, checked afresh."""
        for box in (self._box("mailbox"), self._box("quarantine_mailbox")):
            jid = self._scan(box).get(message_id) if box else None
            if jid:
                self._jmap_ids[message_id] = jid
                return next(iter(self.get([message_id])), None)
        return None

    def find_all(self, message_ids: list[str]) -> dict[str, Envelope]:
        """Several messages, from the feed mailbox or the quarantine mailbox, checked afresh.
        Each mailbox is scanned once."""
        wanted, jids = set(message_ids), {}
        for box in (self._box("mailbox"), self._box("quarantine_mailbox")):
            if box:
                for mid, jid in self._scan(box).items():
                    if mid in wanted:
                        jids.setdefault(mid, jid)
        self._jmap_ids.update(jids)
        return {e.message_id: e for e in self.get(list(jids))} if jids else {}

    def _scan(self, box: str) -> dict[str, str]:
        """Message-ID -> JMAP id for a whole mailbox, oldest first."""
        out: dict[str, str] = {}
        for email in self._get(self._query(box), ["id", "messageId"]):
            out.setdefault(_message_id(email), email["id"])
        return out

    def _query(self, box: str) -> list[str]:
        """Every JMAP id in a mailbox, oldest first. The server may return short pages.

        All pages are read before any mail is moved, as moving it would shift later pages."""
        ids: list[str] = []
        while True:
            args = {
                "accountId": self.client.account,
                "filter": {"inMailbox": box},
                "sort": [{"property": "receivedAt", "isAscending": True}],
                "position": len(ids),
                "limit": PAGE,
            }
            page = self.client.call([["Email/query", args, "q"]])[0][1]["ids"]
            if not page:
                return list(dict.fromkeys(ids))
            ids += page

    def _get(self, ids: list[str], properties: list[str]) -> Iterable[dict[str, Any]]:
        for n in range(0, len(ids), PAGE):
            args = {
                "accountId": self.client.account,
                "ids": ids[n : n + PAGE],
                "properties": properties,
                "fetchTextBodyValues": "bodyValues" in properties,
                "maxBodyValueBytes": 200000,
            }
            yield from self.client.call([["Email/get", args, "g"]])[0][1]["list"]

    def _envelope(self, e: dict[str, Any]) -> Envelope:
        sender = ((e.get("from") or [{}])[0].get("email") or "").lower()
        to_addrs = [a.get("email", "") for a in e.get("to") or []]
        ok, checks, route = verify(
            e.get("header:Authentication-Results:asText:all") or [],
            sender,
            to_addrs,
            self.cfg.get("senders", []),
            self.token,
        )
        text = "\n".join(
            (e.get("bodyValues") or {}).get(p["partId"], {}).get("value", "")
            for p in e.get("textBody") or []
            if p.get("partId")
        )
        atts = []
        for a in e.get("attachments") or []:
            blob, name, mime = (
                a["blobId"],
                a.get("name") or "attachment",
                (a.get("type") or "").lower(),
            )
            atts.append(
                Attachment(
                    name=name,
                    mime_type=mime,
                    size=a.get("size", 0),
                    fetch=lambda b=blob, n=name, m=mime: self.client.download(b, n, m),
                )
            )
        mid = _message_id(e)
        return Envelope(
            feed=self.name,
            message_id=mid,
            received_at=e.get("receivedAt", ""),
            sender=sender,
            sender_verified=ok,
            text=text,
            subject=e.get("subject") or "",
            route=route,
            attachments=atts,
            in_reply_to=list(e.get("inReplyTo") or []) + list(e.get("references") or []),
            verification={**checks, "jmap_id": e["id"]},
        )

    def ack(self, message_id: str, outcome: str) -> None:
        target = self._box(
            "quarantine_mailbox"
            if outcome == "quarantined"
            else "unrouted_mailbox" if outcome == "unrouted" else "processed_mailbox"
        )
        if not target:
            return  # leave it where it is
        acct = self.client.account
        if self.client.session.get("accounts", {}).get(acct, {}).get("isReadOnly"):
            raise UsageError("the JMAP token is read-only, so mail cannot be moved")
        jid = self._jmap_ids.get(message_id)
        if not jid:
            raise ProviderError("the message was not found in the feed")
        patch = {"mailboxIds": {target: True}, "keywords/$seen": True}
        done, now = self.client.call(
            [
                ["Email/set", {"accountId": acct, "update": {jid: patch}}, "s"],
                ["Email/get", {"accountId": acct, "ids": [jid], "properties": ["mailboxIds"]}, "g"],
            ]
        )
        refused = (done[1].get("notUpdated") or {}).get(jid)
        if refused:
            why = refused.get("description") or refused.get("type")
            raise ProviderError(f"the server refused to move the message: {why}")
        # look at where it is now, rather than trust that it moved
        if [e.get("mailboxIds") for e in now[1]["list"]] != [{target: True}]:
            raise ProviderError("the message is not in the target mailbox after the move")


class JmapNotifier:
    def __init__(self, app, name: str, cfg: dict[str, Any]):
        self.name = name
        self.cfg = cfg
        self.client = JmapClient(app, cfg)
        if not cfg.get("from") or not cfg.get("to"):
            raise UsageError(f"notifier {name}: set from and to")

    def send(self, report: Report, reply_to: str | None = None) -> str:
        acct = self.client.account
        boxes = self.client.mailbox_ids()
        sent = boxes.get("role:sent") or boxes.get("Sent")
        ids = self.client.call(
            [["Identity/get", {"accountId": acct}, "i"]], (CORE, MAIL, SUBMISSION)
        )
        identity = next(
            (i for i in ids[0][1]["list"] if i["email"].lower() == self.cfg["from"].lower()), None
        )
        if not identity:
            raise UsageError(f"no JMAP identity for {self.cfg['from']}")
        draft: dict[str, Any] = {
            "mailboxIds": {sent: True},
            "keywords": {"$seen": True},
            "from": [
                {"email": self.cfg["from"], "name": self.cfg.get("from_name", "Book catalogue")}
            ],
            "to": [{"email": t} for t in self.cfg["to"]],
            "subject": report.subject,
            "messageId": [report.message_id],
            "bodyValues": {"body": {"value": report.body}},
            "textBody": [{"partId": "body", "type": "text/plain"}],
        }
        if reply_to or report.in_reply_to:
            ref = reply_to or report.in_reply_to
            draft["inReplyTo"] = [ref]
            draft["references"] = [ref]
        self.client.call(
            [
                ["Email/set", {"accountId": acct, "create": {"draft": draft}}, "e"],
                [
                    "EmailSubmission/set",
                    {
                        "accountId": acct,
                        "create": {"sub": {"identityId": identity["id"], "emailId": "#draft"}},
                    },
                    "s",
                ],
            ],
            (CORE, MAIL, SUBMISSION),
        )
        return report.message_id
