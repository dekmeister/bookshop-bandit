"""JSON Schemas shipped with bookshop-bandit-core (schema/ in the repo)."""

from __future__ import annotations

import json
from functools import lru_cache
from importlib import resources
from typing import Any

import jsonschema
from referencing import Registry, Resource

from .errors import ValidationError

BASE = "https://bookshop-bandit.invalid/schema/"


@lru_cache(maxsize=None)
def load(name: str) -> dict[str, Any]:
    """load('llm/read_regions') -> schema dict."""
    return json.loads(
        resources.files("bookshop_bandit_core.schema").joinpath(f"{name}.json").read_text("utf-8")
    )


@lru_cache(maxsize=None)
def registry() -> Registry:
    root = resources.files("bookshop_bandit_core.schema")
    pairs = []
    for sub in root.iterdir():
        if sub.is_dir() and not sub.name.startswith("_"):
            for f in sub.iterdir():
                if f.name.endswith(".json"):
                    pairs.append(
                        (
                            f"{BASE}{sub.name}/{f.name}",
                            Resource.from_contents(json.loads(f.read_text("utf-8"))),
                        )
                    )
    return Registry().with_resources(pairs)


def errors(name: str, data: Any) -> list[str]:
    v = jsonschema.Draft202012Validator(load(name), registry=registry())
    return [
        f"{'/'.join(str(p) for p in e.absolute_path) or '(root)'}: {e.message}"
        for e in sorted(v.iter_errors(data), key=lambda e: list(e.absolute_path))
    ]


def validate(name: str, data: Any) -> None:
    errs = errors(name, data)
    if errs:
        raise ValidationError(
            f"output does not match schema/{name}.json", data={"errors": errs[:20]}
        )
