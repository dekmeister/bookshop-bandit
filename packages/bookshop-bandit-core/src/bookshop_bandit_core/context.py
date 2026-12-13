"""`bookshop-bandit context`: everything a generic skill needs to adapt to this instance."""

from __future__ import annotations

from typing import Any

from . import instance, locations, tags
from .app import App
from .feeds import held_mail


def build(app: App) -> dict[str, Any]:
    cfg = app.config
    out: dict[str, Any] = {
        "instance": instance.show(app),
        "locations": locations.tree(app),
        "profile": {"settings": cfg.profile, "house_rules": cfg.profile_md},
        "thresholds": {
            "match.auto_threshold": cfg.threshold("match.auto_threshold"),
            "match.margin": cfg.threshold("match.margin"),
            "match.read_confidence": cfg.threshold("match.read_confidence"),
            "match.title_accept_confidence": cfg.threshold("match.title_accept_confidence"),
            "ingest.auto_accept": cfg.threshold("ingest.auto_accept"),
            "ingest.auto_accept_titles": cfg.threshold("ingest.auto_accept_titles"),
        },
        "llm_provider": cfg.get("llm.provider"),
        "agent_models": cfg.get("llm.agent_models"),
        "tag_groups": [
            {k: g[k] for k in ("name", "applies_to", "cardinality", "vocabulary", "visibility")}
            | {"values": [v["value"] for v in g["values"]]}
            for g in tags.list_groups(app)
        ],
        "counts": {
            "works": app.db.scalar("SELECT count(*) FROM works"),
            "copies": app.db.scalar(
                "SELECT count(*) FROM copies WHERE status IN ('present', 'missing')"
            ),
        },
        "staged": {},
        "tasks": {},
        "held_mail": held_mail(app),
        "audits_due": [],
    }
    if app.db.table_exists("ingest_items"):
        out["staged"] = {
            r["status"]: r["n"]
            for r in app.db.all(
                "SELECT status, count(*) AS n FROM ingest_items WHERE status IN ('pending', 'needs_input')"
                " GROUP BY status"
            )
        }
    if app.db.table_exists("llm_tasks"):
        out["tasks"] = {
            r["status"]: r["n"]
            for r in app.db.all(
                "SELECT status, count(*) AS n FROM llm_tasks WHERE status IN ('queued', 'claimed', 'failed')"
                " GROUP BY status"
            )
        }
    return out
