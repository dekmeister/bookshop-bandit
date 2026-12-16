"""Configuration, policy, profile and secrets for one instance.

Each file is looked up in the instance directory first, then in
``$BOOKSHOP_BANDIT_CONFIG_DIR`` (default ``~/.config/bookshop-bandit``).
"""

from __future__ import annotations

import copy
import os
import tomllib
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "match": {
        "auto_threshold": 0.85,
        "margin": 0.10,
        "top_n": 5,
        "read_confidence": 0.6,
        "partial_confidence": 0.9,  # split/missed books read below this are PARTIAL_SPINE
        "plausible_threshold": 0.7,
        "title_accept_confidence": 0.9,  # a title-only read below this is never auto-accepted
    },
    "ingest": {"auto_accept": True, "auto_accept_titles": True, "default_location": None},
    # A book read from a photo that is already held or staged: the same book at the same place
    # (reshoot) or somewhere else (moved). "auto" links it as another sighting of that copy
    # and counts it; "ask" holds it for one confirmation (stage confirm). See reconcile.py.
    "reconcile": {"reshoot": "auto", "moved": "ask"},
    "providers": {
        "order": ["openlibrary", "googlebooks"],
        "timeout": 15.0,
        "cache_ttl_days": 90,
        "min_interval": None,  # seconds; None uses each source's own pace
        "rate_limit_cooldown": 900,
        "contact": None,
        "batch_size": 20,  # title reads per combined search; below 2 turns it off
    },
    "llm": {
        "provider": "interactive",
        "max_attempts": 3,
        "lease_seconds": 1800,
        "max_tasks_per_run": 20,
        # Models for the subagents an interactive session starts, per task kind
        # (names its harness knows, e.g. haiku, sonnet, opus).
        "agent_models": {
            "redact_photo": "sonnet",
            "redact_refine": "sonnet",
            "read_tile": "haiku",
            "review_tiles": "sonnet",
        },
        # API providers, chosen with llm.provider or `tasks run --provider`. The model is
        # models.<kind>, else model. Keys are secrets: llm.<name>.api_key.
        "providers": {
            "openrouter": {
                "plugin": "openai-compat",
                "base_url": "https://openrouter.ai/api/v1",
                "model": "anthropic/claude-haiku-5.5",
                "models": {
                    "redact_photo": "anthropic/claude-sonnet-5.5",
                    "redact_refine": "anthropic/claude-sonnet-5.5",
                    "review_tiles": "anthropic/claude-sonnet-5.5",
                },
            },
        },
    },
    "vision": {
        "pipeline": "classical",  # or "tiles": LLM-read overlapping tiles (vision/tiles)
        "ocr": "tesseract",
        "sheet_size": 10,
        "barcode": True,
        # The privacy screen (vision/redact.py): before anything is cut from a new photo, a
        # model finds personal items (family photos, letters, cards, certificates) on a small
        # preview, fixes their edges on close-ups, and they are blacked out of the stored
        # photo for good. mode: "llm" or "off". preview, closeup: long sides in px.
        # margin: outlines grow by this fraction of the photo's long side.
        "redact": {"mode": "llm", "preview": 768, "closeup": 768, "margin": 0.0025},
        # tiles pipeline: rendered tile size and overlap (px), ruler border, and the long
        # side photos are scaled to for tiling (coordinates stay in full-photo pixels).
        # review: auto (a review_tiles task when anything is flagged), always or never;
        # at most review_patches close-ups of review_patch px.
        "tiles": {
            "size": 1832,
            "overlap": 846,
            "ruler": 48,
            "max_side": 3750,
            "review": "auto",
            "review_patches": 8,
            "review_patch": 1100,
        },
    },
    "covers": {"download": False},
    "publish": {"auto": False, "outputs": []},
    "feeds": {},
    "notifiers": {},
    "routes": {},
    "run": {"notify": []},
}

DEFAULT_POLICY: dict[str, Any] = {
    "tables": {
        "works": "public",
        "editions": "public",
        "authors": "public",
        "publishers": "public",
        "series": "public",
        "copies": "private",
        "locations": "private",
    },
    "tag_groups": {"allow": []},
    "public": {"copy_count": True, "formats": True, "show_site": False},
    "columns": {
        "works": [
            "id",
            "title",
            "subtitle",
            "first_published_year",
            "language",
            "ol_work_key",
            "wikidata_qid",
            "series_index",
        ],
        "editions": ["id", "isbn13", "isbn10", "year", "format", "pages", "language", "cover_url"],
        "authors": ["id", "name", "sort_name", "ol_author_key", "wikidata_qid"],
        "publishers": ["id", "name", "wikidata_qid"],
        "series": ["id", "name", "ol_series_key"],
    },
}


def config_dir() -> Path:
    return Path(
        os.environ.get("BOOKSHOP_BANDIT_CONFIG_DIR", Path.home() / ".config" / "bookshop-bandit")
    )


def default_instance_dir() -> Path:
    env = os.environ.get("BOOKSHOP_BANDIT_INSTANCE")
    if env:
        return Path(env)
    return (
        Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "bookshop-bandit"
    )


def deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def find_file(root: Path, name: str) -> Path | None:
    for d in (root, config_dir()):
        p = Path(d) / name
        if p.is_file():
            return p
    return None


def _load_toml(root: Path, name: str) -> dict[str, Any]:
    p = find_file(root, name)
    if not p:
        return {}
    with open(p, "rb") as fh:
        return tomllib.load(fh)


class Config:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.data = deep_merge(DEFAULT_CONFIG, _load_toml(self.root, "config.toml"))
        self.policy = deep_merge(DEFAULT_POLICY, _load_toml(self.root, "policy.toml"))
        self.profile = _load_toml(self.root, "profile.toml")
        md = find_file(self.root, "profile.md")
        self.profile_md = md.read_text(encoding="utf-8") if md else ""
        self._secrets: dict[str, Any] | None = None

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def secret(self, name: str) -> str | None:
        """Secrets come from BOOKSHOP_BANDIT_<NAME> env vars or secrets.toml (mode 600)."""
        env = os.environ.get("BOOKSHOP_BANDIT_" + name.upper().replace(".", "_"))
        if env:
            return env
        if self._secrets is None:
            self._secrets = _load_toml(self.root, "secrets.toml")
        node: Any = self._secrets
        for part in name.split("."):
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return str(node)

    def threshold(self, dotted: str, default: Any = None) -> Any:
        """Profile-level threshold overrides win over config."""
        over = self.profile.get("thresholds", {})
        key = dotted.replace(".", "_")
        if key in over:
            return over[key]
        return self.get(dotted, default)
