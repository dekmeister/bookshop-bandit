"""Regenerate fixtures/merge/: three instance artefacts, instances.json and the
expected merge result, for the viewer project.

    uv run python scripts/make_merge_fixture.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tests"))

from merge_fixture import MERGE_NOW, build_artefacts, build_instances  # noqa: E402

from bookshop_bandit_core.merge import merge  # noqa: E402


def dump(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


def main() -> None:
    out = REPO / "fixtures" / "merge"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["BOOKSHOP_BANDIT_CONFIG_DIR"] = str(Path(tmp) / "no-config")
        apps = build_instances(Path(tmp))
        arts = build_artefacts(apps)
        for a in apps.values():
            a.close()
    for slug, art in arts.items():
        dump(out / f"{slug}.json", art)
    (out / "instances.json").write_text(
        "".join(
            json.dumps({"slug": s, "url": f"/instances/{s}/catalogue.json"}) + "\n" for s in arts
        )
    )
    dump(
        out / "expected-merge.json",
        merge([arts[s] for s in ("attic", "office", "storage")], now=MERGE_NOW),
    )
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
