"""Target plugins (entry-point group ``bookshop_bandit.targets``): push rendered files.

Every target writes to a temporary name and renames, manifest last, so a
viewer never reads a half-written artefact.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Protocol

from ..errors import ProviderError, UsageError
from ..plugins import register_builtin

register_builtin(
    "bookshop_bandit.targets", "local", "bookshop_bandit_core.publish.targets:LocalTarget"
)
register_builtin(
    "bookshop_bandit.targets", "rsync", "bookshop_bandit_core.publish.targets:RsyncTarget"
)


class Target(Protocol):
    name: str

    def push(self, files: list[Path], src_dir: Path) -> dict[str, Any]: ...


def parse(spec: str) -> tuple[str, str]:
    """'rsync:nfs:/instances/attic/' -> ('rsync', 'nfs:/instances/attic/')."""
    kind, sep, dest = spec.partition(":")
    if not sep or not dest:
        raise UsageError(f"target must look like KIND:DESTINATION, got '{spec}'")
    return kind, dest


class LocalTarget:
    name = "local"

    def __init__(self, dest: str, options: dict[str, Any] | None = None):
        self.dest = Path(os.path.expanduser(dest))

    def push(self, files: list[Path], src_dir: Path) -> dict[str, Any]:
        self.dest.mkdir(parents=True, exist_ok=True)
        ordered = [f for f in files if f.name != "manifest.json"] + [
            f for f in files if f.name == "manifest.json"
        ]
        for f in ordered:
            rel = f.relative_to(src_dir)
            final = self.dest / rel
            final.parent.mkdir(parents=True, exist_ok=True)
            tmp = final.with_name(f".{final.name}.tmp-{os.getpid()}")
            shutil.copyfile(f, tmp)
            os.replace(tmp, final)
        return {
            "target": f"local:{self.dest}",
            "files": [str(f.relative_to(src_dir)) for f in ordered],
        }


class RsyncTarget:
    """rsync over SSH with a key restricted to one path. ``--delay-updates`` puts all
    files in place at the end, and the manifest goes in a second pass."""

    name = "rsync"

    def __init__(self, dest: str, options: dict[str, Any] | None = None):
        self.dest = dest if dest.endswith("/") else dest + "/"
        self.options = options or {}

    def _cmd(self, src: list[str]) -> list[str]:
        cmd = ["rsync", "-rt", "--delay-updates", "--chmod=F644,D755"]
        key = self.options.get("ssh_key")
        if key:
            cmd += [
                "-e",
                f"ssh -i {os.path.expanduser(key)} -o BatchMode=yes -o IdentitiesOnly=yes",
            ]
        return cmd + src + [self.dest]

    def push(self, files: list[Path], src_dir: Path) -> dict[str, Any]:
        if not shutil.which("rsync"):
            raise ProviderError("rsync is not installed")
        body = [str(f) for f in files if f.name != "manifest.json"]
        last = [str(f) for f in files if f.name == "manifest.json"]
        if ":" not in self.dest.split("/")[0]:
            Path(self.dest).mkdir(parents=True, exist_ok=True)
        for batch in (body, last):
            if not batch:
                continue
            proc = subprocess.run(self._cmd(batch), capture_output=True, text=True, timeout=600)
            if proc.returncode != 0:
                raise ProviderError(
                    f"rsync failed ({proc.returncode}): {proc.stderr.strip()[:500]}"
                )
        return {"target": f"rsync:{self.dest}", "files": [Path(f).name for f in body + last]}
