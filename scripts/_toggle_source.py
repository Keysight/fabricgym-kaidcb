#!/usr/bin/env python3
"""Switch where this plugin gets FabricGym: PyPI (committed) or a sibling checkout.

The committed pyproject.toml names no source for fabricgym, so it resolves from
PyPI through the [project] dependency floor. Dev-link mode appends a
[tool.uv.sources] block that points at ../fabricgym, for developing against a
local core checkout.

Modes:

    dev           Append the dev-link block (`just dev-link`). Idempotent.
    release       Remove it (`just unlink`). Idempotent.
    pre-commit    If the block is present, remove it for this commit, record a
                  marker and `git add pyproject.toml`, so a commit never carries
                  it. Always lets the commit proceed.
    post-commit   Put the block back if the marker is present. Always returns 0.
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

PYPROJECT = pathlib.Path("pyproject.toml")
MARKER = pathlib.Path(".dev-link-active")

BLOCK = (
    "\n[tool.uv.sources]\n"
    "# dev-link (scripts/_toggle_source.py): FabricGym from the sibling checkout.\n"
    "# `just unlink` removes this block; commits never carry it.\n"
    'fabricgym = { path = "../fabricgym", editable = true }\n'
)


def to_dev(text: str) -> str:
    if BLOCK in text:
        return text
    if "[tool.uv.sources]" in text:
        sys.exit(
            "ERROR: pyproject.toml already has a [tool.uv.sources] table; add the path line by hand"
        )
    return text.rstrip("\n") + "\n" + BLOCK


def to_release(text: str) -> str:
    return text.replace(BLOCK, "").rstrip("\n") + "\n" if BLOCK in text else text


def cmd_dev() -> None:
    PYPROJECT.write_text(to_dev(PYPROJECT.read_text()))
    print("fabricgym resolves from ../fabricgym (dev-link)")


def cmd_release() -> None:
    PYPROJECT.write_text(to_release(PYPROJECT.read_text()))
    print("fabricgym resolves from PyPI (committed form)")


def cmd_pre_commit() -> None:
    text = PYPROJECT.read_text()
    if BLOCK not in text:
        return
    MARKER.write_text("dev-link was active before this commit\n")
    PYPROJECT.write_text(to_release(text))
    subprocess.run(["git", "add", str(PYPROJECT)], check=True)
    print("dev-link block left out of this commit; restored after it")


def cmd_post_commit() -> None:
    if not MARKER.exists():
        return
    MARKER.unlink()
    PYPROJECT.write_text(to_dev(PYPROJECT.read_text()))
    print("dev-link block restored after commit")


def main(argv: list[str]) -> None:
    handlers = {
        "dev": cmd_dev,
        "release": cmd_release,
        "pre-commit": cmd_pre_commit,
        "post-commit": cmd_post_commit,
    }
    if len(argv) != 2 or argv[1] not in handlers:
        sys.exit("usage: _toggle_source.py {dev|release|pre-commit|post-commit}")
    handlers[argv[1]]()


if __name__ == "__main__":
    main(sys.argv)
