"""Contract tests: the JSON shapes skills depend on (schema/cli/*.json)."""

from __future__ import annotations

import json

import cv2

from bookshop_bandit_core import schemas
from bookshop_bandit_core.vision.synthetic import make_shelf


def check(name, data):
    assert schemas.errors(f"cli/{name}", data) == [], name


def test_context_agent_models(cli, root):
    _, out = cli("context")
    assert out["agent_models"] == {
        "redact_photo": "sonnet",
        "redact_refine": "sonnet",
        "read_tile": "haiku",
        "review_tiles": "sonnet",
    }
    with open(root / "config.toml", "a") as fh:
        fh.write('[llm.agent_models]\nread_tile = "sonnet"\n')
    _, out = cli("context")
    check("context", out)
    assert out["agent_models"] == {
        "redact_photo": "sonnet",
        "redact_refine": "sonnet",
        "read_tile": "sonnet",
        "review_tiles": "sonnet",
    }


def test_skill_command_shapes(cli, tmp_path):
    cli("locations", "add", "Attic/Study/Case 2")
    code, out = cli("locations", "list")
    check("locations-list", out)
    code, out = cli("context")
    check("context", out)

    img, _ = make_shelf(seed=1)
    cv2.imwrite(str(tmp_path / "s.jpg"), img)
    code, prep = cli(
        "vision", "prep", str(tmp_path / "s.jpg"), "--location", "Study/Case 2", "--no-ocr"
    )
    assert code == 0
    check("vision-prep", prep)
    coded = next(r for r in prep["regions"] if r["barcode"])

    batch = {
        "photo_id": prep["photo_id"],
        "regions": [
            {
                "index": coded["index"],
                "title": "Piranesi",
                "authors": ["Susanna Clarke"],
                "confidence": 0.9,
            },
            {"index": 1, "title": "Hobbit Fellowship"},
            {"index": 2, "unreadable": "blur"},
        ],
    }
    (tmp_path / "b.json").write_text(json.dumps(batch))
    code, out = cli("stage", "add", "--batch", str(tmp_path / "b.json"))
    assert code == 3
    check("stage-summary", out)
    assert out["accepted"] == 1 and out["staged"] == 2

    code, out = cli("stage", "list")
    check("stage-list", out)
    first = out["items"][0]
    code, out = cli("stage", "resolve", first["id"], "--answer", "1")
    check("stage-resolve", out)
    still_open = cli("stage", "list")[1]["items"]
    code, out = cli("stage", "reject", still_open[0]["id"])
    check("stage-resolve", out)
    assert out["item"]["status"] == "rejected"

    code, out = cli("search", "piranesi")
    check("search", out)

    cli("vision", "prep", str(tmp_path / "s.jpg"), "--no-ocr", "--queue")
    code, out = cli("tasks", "next")
    check("tasks-next", out)
    code, out = cli("tasks", "next")
    check("tasks-next", out)
    assert out["task"] is None


def test_invalid_batch_is_usage_error(cli, tmp_path):
    (tmp_path / "b.json").write_text(
        json.dumps({"regions": [{"index": 1, "title": "x", "do": "rm -rf"}]})
    )
    code, out = cli("stage", "add", "--batch", str(tmp_path / "b.json"))
    assert code == 2 and out["error"]["code"] == "INVALID"
