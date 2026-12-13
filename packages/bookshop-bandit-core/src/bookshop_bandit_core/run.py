"""`bookshop-bandit run`: the timer's batch run. Every step is idempotent, so a missed
or repeated run is harmless."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import export, llm, reports, staging
from .app import App
from .errors import BookshopBanditError


def run(app: App, *, notify: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {"errors": []}

    def step(name: str, fn):
        try:
            out[name] = fn()
        except BookshopBanditError as e:
            out["errors"].append({"step": name, **e.to_dict()})

    from .feeds import feed_configs, process
    from .publish.service import publish

    if feed_configs(app):
        step("feeds", lambda: process(app))
    step("retry", lambda: len(staging.retry_pending(app)))
    step("llm", lambda: llm.run_provider(app))
    stopped = out.get("llm", {}).get("stopped")
    if stopped:
        out["errors"].append({"step": "llm", "code": "PROVIDER", "message": stopped})
    step(
        "publish", lambda: _publish_summary(publish(app, push=bool(app.config.get("publish.auto"))))
    )
    path = app.config.get("backup.export_path")
    if path:
        step("backup", lambda: {"path": str(_export(app, path))})
    if notify:
        sent = []
        for name in app.config.get("run.notify") or []:
            try:
                sent.append({"notifier": name, **reports.send(app, name)})
            except BookshopBanditError as e:
                out["errors"].append({"step": f"notify:{name}", **e.to_dict()})
        out["reports"] = sent
    with app.write():
        app.log(
            "run", "instance", app.instance["id"], {"errors": len(out["errors"])}, source="timer"
        )
    return out


def _publish_summary(res: dict[str, Any]) -> dict[str, Any]:
    return {
        "works": res["counts"]["works"],
        "outputs": [
            {
                "name": o["name"],
                "pushed": o["pushed"],
                "added": len(o["diff"]["added"]),
                "removed": len(o["diff"]["removed"]),
                "changed": len(o["diff"]["changed"]),
            }
            for o in res["outputs"]
        ],
    }


def _export(app: App, path: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = app.root / p
    p.parent.mkdir(parents=True, exist_ok=True)
    export.export_json(app, p)
    return p
