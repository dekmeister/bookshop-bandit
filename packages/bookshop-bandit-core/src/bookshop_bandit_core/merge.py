"""Reference merge of published artefacts from any number of instances (SC-05).

This is the executable form of the spec's merge rules, for the viewer project
and for tests. It is stateless and idempotent: the same artefacts always give
the same result, and deletions are handled by absence.

Rules: works merge by ol_work_key, then any shared ISBN-13, then a manual
match key, then title + first-author key (marked fuzzy, only between
artefacts with the same normaliser major, never within one instance, never
across differing ol_work_keys). Authors by ol_author_key or wikidata_qid, then
normalised name. Publishers by wikidata_qid, then normalised name (imprints
collapsed to parent). Field conflicts: the most recently built artefact wins;
every conflict is reported.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from . import timeutil

SUPPORTED_MAJORS = {1}
STALE_DAYS = 30
FIELDS = (
    "title",
    "subtitle",
    "first_published_year",
    "language",
    "ol_work_key",
    "wikidata_qid",
    "series_index",
)


def _major(v: str | None) -> int | None:
    try:
        return int(str(v).split(".")[0])
    except (TypeError, ValueError):
        return None


class _UF:
    def __init__(self) -> None:
        self.parent: dict[Any, Any] = {}
        self.members: dict[Any, list[Any]] = {}

    def find(self, x):
        if x not in self.parent:
            self.parent[x] = x
            self.members[x] = [x]
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            keep, drop = min(ra, rb), max(ra, rb)
            self.parent[drop] = keep
            self.members[keep] += self.members.pop(drop)


def merge(artefacts: list[dict[str, Any]], *, now: str | None = None) -> dict[str, Any]:
    report: dict[str, list[Any]] = {"rejected": [], "skipped": [], "stale": [], "conflicts": []}
    accepted: list[dict[str, Any]] = []
    seen_ids: dict[str, str] = {}
    current = timeutil.parse(now) if now else timeutil.utcnow()
    for art in artefacts:
        inst = art.get("instance", {})
        if _major(art.get("schema_version")) not in SUPPORTED_MAJORS:
            report["skipped"].append(
                {
                    "slug": inst.get("slug"),
                    "schema_version": art.get("schema_version"),
                    "reason": "unsupported schema major version",
                }
            )
            continue
        if inst.get("id") in seen_ids:
            report["rejected"].append(
                {
                    "slug": inst.get("slug"),
                    "id": inst.get("id"),
                    "reason": f"instance id already used by '{seen_ids[inst['id']]}'"
                    " (copied database? use `bookshop-bandit instance fork`)",
                }
            )
            continue
        seen_ids[inst["id"]] = inst.get("slug")
        if current - timeutil.parse(inst["built_at"]) > timedelta(days=STALE_DAYS):
            report["stale"].append({"slug": inst["slug"], "built_at": inst["built_at"]})
        accepted.append(art)

    # newest first, so "most recently built wins" is "first value seen wins"
    accepted.sort(key=lambda a: (a["instance"]["built_at"], a["instance"]["id"]), reverse=True)
    nodes: list[tuple[int, dict[str, Any]]] = []  # (artefact index, work)
    for ai, art in enumerate(accepted):
        for w in art.get("works", []):
            nodes.append((ai, w))
    uf = _UF()
    for i in range(len(nodes)):
        uf.find(i)

    def index_by(keyfn) -> dict[Any, list[int]]:
        idx: dict[Any, list[int]] = {}
        for i, (_ai, w) in enumerate(nodes):
            for k in keyfn(w):
                if k:
                    idx.setdefault(k, []).append(i)
        return idx

    match_kind: dict[int, str] = {}
    for kind, fn in (
        ("ol_work_key", lambda w: [w.get("ol_work_key")]),
        ("isbn13", lambda w: w.get("match_keys", {}).get("isbn13", [])),
        ("manual", lambda w: [w.get("match_keys", {}).get("manual")]),
    ):
        for members in index_by(fn).values():
            for m in members[1:]:
                a_ol, b_ol = nodes[members[0]][1].get("ol_work_key"), nodes[m][1].get("ol_work_key")
                if kind == "isbn13" and a_ol and b_ol and a_ol != b_ol:
                    report["conflicts"].append(
                        {
                            "type": "isbn_vs_ol_work_key",
                            "ol_work_keys": sorted({a_ol, b_ol}),
                            "resolution": "ISBN wins",
                        }
                    )
                uf.union(members[0], m)
                match_kind.setdefault(uf.find(m), kind)

    # fuzzy: title + first author, same normaliser major, different instances, compatible OL keys
    by_fuzzy: dict[tuple[Any, str], list[int]] = {}
    for i, (ai, w) in enumerate(nodes):
        key = w.get("match_keys", {}).get("title_author")
        if key:
            major = _major(accepted[ai]["instance"].get("normaliser_version"))
            by_fuzzy.setdefault((major, key), []).append(i)
    for members in by_fuzzy.values():
        for m in members[1:]:
            r0, rm = uf.find(members[0]), uf.find(m)
            if r0 == rm:
                continue
            groups = uf.members[r0] + uf.members[rm]
            insts = [nodes[j][0] for j in groups]
            ols = {nodes[j][1].get("ol_work_key") for j in groups} - {None}
            same_instance = len(insts) != len(set(insts))
            if len(ols) > 1 or same_instance:
                continue
            uf.union(members[0], m)
            match_kind[uf.find(m)] = "fuzzy"

    groups = {root: list(m) for root, m in uf.members.items()}
    works = [
        _merge_group(accepted, nodes, members, match_kind.get(root, "single"), report)
        for root, members in groups.items()
    ]
    works.sort(key=lambda w: (w.get("title") or "", w["source_ids"][0]))
    return {
        "sources": [
            {
                "id": a["instance"]["id"],
                "slug": a["instance"]["slug"],
                "built_at": a["instance"]["built_at"],
            }
            for a in sorted(accepted, key=lambda a: a["instance"]["slug"])
        ],
        "works": works,
        "report": report,
    }


def _merge_group(accepted, nodes, members, kind, report) -> dict[str, Any]:
    members = sorted(members)  # newest artefact first (see sort above)
    out: dict[str, Any] = {"match": kind if len(members) > 1 else "single"}
    for f in FIELDS:
        values = [(accepted[nodes[i][0]]["instance"]["slug"], nodes[i][1].get(f)) for i in members]
        present = [(s, v) for s, v in values if v not in (None, "")]
        if present:
            out[f] = present[0][1]
            if len({repr(v) for _, v in present}) > 1:
                report["conflicts"].append(
                    {
                        "type": "field",
                        "field": f,
                        "title": out.get("title"),
                        "values": {s: v for s, v in present},
                        "winner": present[0][0],
                    }
                )
    out["series"] = next(
        (nodes[i][1].get("series") for i in members if nodes[i][1].get("series")), None
    )
    out["authors"] = _merge_people(nodes, members)
    editions: dict[str, dict[str, Any]] = {}
    holdings: dict[str, int] = {}
    for i in members:
        slug = accepted[nodes[i][0]]["instance"]["slug"]
        for e in nodes[i][1].get("editions", []):
            key = e.get("isbn13") or f"id:{e['id']}"
            cc = e.get("copy_count", 0) or 0
            holdings[slug] = holdings.get(slug, 0) + cc
            if key in editions:
                editions[key]["holdings"][slug] = editions[key]["holdings"].get(slug, 0) + cc
                continue
            ed = {k: v for k, v in e.items() if k not in ("copy_count", "sites")}
            ed["publishers"] = _merge_publishers(e.get("publishers", []))
            ed["holdings"] = {slug: cc}
            editions[key] = ed
    out["editions"] = sorted(
        editions.values(), key=lambda e: (e.get("year") or 0, e.get("isbn13") or "", e["id"])
    )
    out["holdings"] = dict(sorted(holdings.items()))
    out["sources"] = sorted({accepted[nodes[i][0]]["instance"]["slug"] for i in members})
    out["source_ids"] = sorted(nodes[i][1]["id"] for i in members)
    return out


def _merge_people(nodes, members) -> list[dict[str, Any]]:
    people: list[dict[str, Any]] = []
    for i in members:
        for a in nodes[i][1].get("authors", []):
            match = next(
                (
                    p
                    for p in people
                    if (a.get("ol_author_key") and a.get("ol_author_key") == p.get("ol_author_key"))
                    or (a.get("wikidata_qid") and a.get("wikidata_qid") == p.get("wikidata_qid"))
                    or (a.get("match_key") and a.get("match_key") == p.get("match_key"))
                ),
                None,
            )
            if match:
                for k in ("ol_author_key", "wikidata_qid"):
                    match[k] = match.get(k) or a.get(k)
                continue
            people.append(
                {
                    k: a.get(k)
                    for k in (
                        "name",
                        "sort_name",
                        "ol_author_key",
                        "wikidata_qid",
                        "role",
                        "position",
                        "match_key",
                    )
                }
            )
    return sorted(people, key=lambda p: (p.get("position") or 0, p.get("sort_name") or ""))


def _merge_publishers(pubs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in pubs:
        if any(
            (p.get("wikidata_qid") and p.get("wikidata_qid") == q.get("wikidata_qid"))
            or (p.get("match_key") and p.get("match_key") == q.get("match_key"))
            for q in out
        ):
            continue
        out.append({k: p.get(k) for k in ("name", "wikidata_qid", "role", "match_key")})
    return out
