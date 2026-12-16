"""M4: the OpenAI-compatible API provider, against a mock endpoint."""

from __future__ import annotations

import json

import httpx
import pytest

from bookshop_bandit_core import llm, locations, schemas, tasks
from bookshop_bandit_core.errors import UsageError
from bookshop_bandit_core.llm.openai_compat import parse_json
from bookshop_bandit_core.vision import pipeline as vpipeline
from bookshop_bandit_core.vision.synthetic import make_shelf

BOOK = {"books": [{"title": "Cloud Atlas", "isbn": "9780340822784"}]}


def reply(content, finish="stop"):
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.001},
        },
    )


@pytest.fixture
def endpoint(app, monkeypatch):
    """A mock OpenRouter: ``queue`` holds the replies, ``seen`` the request bodies."""
    monkeypatch.setenv("BOOKSHOP_BANDIT_LLM_OPENROUTER_API_KEY", "test-key")
    locations.add(app, "Attic/Lounge")

    class Endpoint:
        queue: list = []
        seen: list = []

    def handle(request):
        assert request.headers["authorization"] == "Bearer test-key"
        Endpoint.seen.append(json.loads(request.content))
        return Endpoint.queue.pop(0)

    Endpoint.queue, Endpoint.seen = [], []
    Endpoint.transport = httpx.MockTransport(handle)
    app.override("http.openrouter", Endpoint.transport)
    return Endpoint


def enqueue(app, text="a"):
    return tasks.enqueue(
        app, "parse_text", {"text": text, "location": "Lounge", "instructions": "List books."}
    )


def row(app, tid):
    return app.db.one("SELECT * FROM llm_tasks WHERE id = ?", (tid,))


def run(app, **kw):
    return llm.run_provider(app, name="openrouter", **kw)


def test_task_done_and_usage_logged(app, endpoint):
    tid = enqueue(app)
    endpoint.queue = [reply("```json\n" + json.dumps(BOOK) + "\n```")]
    res = run(app)
    assert (res["done"], res["failed"], res["waiting"], res["stopped"]) == (1, 0, 0, None)
    assert res["usage"] == {"input_tokens": 100, "output_tokens": 20, "cost": 0.001}
    assert schemas.errors("cli/tasks-run", {"ok": True, **res}) == []
    assert row(app, tid)["provider"] == "openrouter:anthropic/claude-haiku-5.5"
    assert app.db.scalar("SELECT count(*) FROM copies") == 1
    assert app.db.scalar("SELECT count(*) FROM events WHERE action = 'llm.usage'") == 1
    body = endpoint.seen[0]
    assert body["provider"] == {"data_collection": "deny"}
    assert body["response_format"]["json_schema"]["strict"] is False
    assert "List books." in body["messages"][1]["content"][0]["text"]


def test_bad_reply_counts_an_attempt_and_is_fed_back(app, endpoint):
    tid = enqueue(app)
    endpoint.queue = [reply('{"nonsense": 1}'), reply("no idea"), reply(json.dumps(BOOK))]
    assert run(app)["failed"] == 1
    assert run(app)["failed"] == 1
    assert row(app, tid)["attempts"] == 2
    assert "previous reply was rejected" in endpoint.seen[1]["messages"][1]["content"][0]["text"]
    assert run(app)["done"] == 1


@pytest.mark.parametrize("status", [401, 402, 404])
def test_provider_failure_stops_the_run_and_costs_no_attempt(app, endpoint, status):
    ids = [enqueue(app, t) for t in "abcdefgh"]
    endpoint.queue = [httpx.Response(status, json={"error": {"message": "no"}})] * 4
    res = run(app)
    assert res["stopped"] and res["done"] == res["failed"] == 0 and res["waiting"] == 8
    assert len(endpoint.seen) == 4  # those in flight, then no more
    assert [(row(app, i)["status"], row(app, i)["attempts"]) for i in ids] == [("queued", 0)] * 8


def test_transient_errors_are_retried(app, endpoint, monkeypatch):
    enqueue(app)
    monkeypatch.setattr("time.sleep", lambda s: None)
    endpoint.queue = [
        httpx.Response(429, headers={"retry-after": "1"}, json={"error": {"message": "slow"}}),
        httpx.Response(200, json={"error": {"code": 502, "message": "down"}}),
        reply(json.dumps(BOOK)),
    ]
    assert run(app)["done"] == 1


def test_silent_endpoint_is_not_retried(app, endpoint):
    tid = enqueue(app)
    calls = []

    def handle(request):
        calls.append(1)
        raise httpx.ReadTimeout("silent", request=request)

    app.override("http.openrouter", httpx.MockTransport(handle))
    res = run(app)
    assert "ReadTimeout" in res["stopped"] and len(calls) == 1
    assert row(app, tid)["status"] == "queued"


def test_rejected_response_format_falls_back(app, endpoint):
    enqueue(app)
    endpoint.queue = [
        httpx.Response(400, json={"error": {"message": "response_format unsupported"}}),
        reply(json.dumps(BOOK)),
    ]
    assert run(app)["done"] == 1
    assert "response_format" not in endpoint.seen[1]


def test_photo_tiles_then_review_in_one_run(app, endpoint, tmp_path):
    img, _ = make_shelf(seed=1)
    path = tmp_path / "s.jpg"
    vpipeline.cv2.imwrite(str(path), img)
    from bookshop_bandit_core.vision.tiles import pipeline as tiles

    prep = tiles.prep(app, path, location="Lounge")
    n = len(prep["task_ids"])
    book = {
        "quad": [[10, 10], [60, 10], [60, 300], [10, 300]],
        "pose": "upright",
        "box_confidence": 0.6,
        "unreadable": "blur",
    }
    endpoint.queue = [reply(json.dumps({"books": [book]}))] * n + [reply('{"changes": []}')]
    res = run(app)
    assert res["done"] == n + 1 and res["failed"] == 0
    review = endpoint.seen[-1]
    assert review["model"] == "anthropic/claude-sonnet-5.5"
    assert sum(p["type"] == "image_url" for p in review["messages"][1]["content"]) >= 1
    assert str(app.data_dir) not in json.dumps(review["messages"])  # no local paths sent


def test_settings_checked(app, monkeypatch):
    monkeypatch.delenv("BOOKSHOP_BANDIT_LLM_OPENROUTER_API_KEY", raising=False)
    with pytest.raises(UsageError, match="no API key"):
        llm.build(app, "openrouter")


def test_parse_json_ignores_surrounding_text():
    assert parse_json('Here: {"a": 1} done') == {"a": 1}


def test_cli_tasks_run_refuses_interactive(cli):
    code, out = cli("tasks", "run")
    assert code == 2 and "interactive" in out["error"]["message"]


def test_photo_screened_then_tiled_in_one_run(root, endpoint, tmp_path):
    cfg = root / "config.toml"
    cfg.write_text(cfg.read_text().replace('mode = "off"', 'mode = "llm"'))
    from bookshop_bandit_core.app import App

    app = App.open(root, actor="test")
    try:
        app.override("http.openrouter", endpoint.transport)
        img, _ = make_shelf(seed=1)
        path = tmp_path / "s.jpg"
        vpipeline.cv2.imwrite(str(path), img)
        res = vpipeline.prep(app, path, location="Lounge", pipeline="tiles")
        assert res["pipeline"] == "redact"
        box = [[100, 80], [260, 80], [260, 240], [100, 240]]
        endpoint.queue = [
            reply(json.dumps({"items": [{"quad": box, "kind": "card"}]})),
            reply(json.dumps({"items": [{"n": 1, "quad": box}]})),
        ] + [reply('{"books": []}')] * 20
        out = run(app)
        assert out["failed"] == 0 and out["done"] >= 3  # find, close-ups, then every tile
        find, refine = endpoint.seen[0], endpoint.seen[1]
        assert find["model"] == refine["model"] == "anthropic/claude-sonnet-5.5"
        text = json.dumps(find["messages"])
        assert '"then"' not in text and str(app.data_dir) not in text
        assert "Photo" in text and "Tile" not in text
        text = json.dumps(refine["messages"])
        assert "Close-up 1" in text and str(app.data_dir) not in text
        assert sum(p["type"] == "image_url" for p in refine["messages"][1]["content"]) == 1
        assert endpoint.seen[2]["model"] == "anthropic/claude-haiku-5.5"  # a tile
    finally:
        app.close()
