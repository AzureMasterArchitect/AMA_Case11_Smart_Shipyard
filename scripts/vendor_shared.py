#!/usr/bin/env python3
"""Vendor the shared core into a function project before azd packages it (Specification/08 §10.1).

azd runs this script as the ``prepackage`` hook of ``yard-tools`` and ``commit-api`` with the service project folder
as the working directory. It copies:

- ``<repo>/src/shared/shipyard_common`` to ``./shipyard_common``;
- with ``--with-seed``, also ``<repo>/data/seed`` to ``./data/seed`` (the Commit API reset reseeds from it).

Stale copies are removed first; ``__pycache__`` folders and compiled files are skipped. The vendored folders are
git-ignored. Works on Windows and POSIX (``python`` or ``python3``).
"""

from __future__ import annotations

import argparse
import shutil
import stat
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SHARED_PACKAGE = REPO_ROOT / "src" / "shared" / "shipyard_common"
SEED_FOLDER = REPO_ROOT / "data" / "seed"
_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo")


def _overlaps(first: Path, second: Path) -> bool:
    return first == second or first in second.parents or second in first.parents


def _remove(path: Path) -> None:
    """Delete a previous copy (a symlink is unlinked, never followed; read-only files are made writable)."""
    if path.is_symlink() or path.is_file():
        path.unlink()
        return
    if not path.exists():
        return
    for child in path.rglob("*"):
        if child.is_file() and not child.is_symlink():
            child.chmod(child.stat().st_mode | stat.S_IWRITE)
    shutil.rmtree(path)


def vendor(source: Path, destination: Path) -> int:
    """Replace ``destination`` with a fresh copy of ``source``; return the number of copied files."""
    source = source.resolve()
    if not source.is_dir():
        raise FileNotFoundError(f"source folder not found: {source}")
    # Resolve only the parent so that a symlinked destination is replaced instead of followed.
    destination = destination.parent.resolve() / destination.name
    if _overlaps(source, destination):
        raise ValueError(f"refusing to vendor {source} into {destination}: the folders overlap")
    _remove(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination, ignore=_IGNORE)
    return sum(1 for item in destination.rglob("*") if item.is_file())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Copy shipyard_common (and optionally data/seed) into the cwd.")
    parser.add_argument("--with-seed", action="store_true", help="also copy data/seed to ./data/seed")
    args = parser.parse_args(argv)

    target = Path.cwd().resolve()
    if target == REPO_ROOT:
        print("[vendor_shared] error: run this script from a service project folder, not the repository root")
        return 2

    jobs = [(SHARED_PACKAGE, target / "shipyard_common")]
    if args.with_seed:
        jobs.append((SEED_FOLDER, target / "data" / "seed"))
    try:
        for source, destination in jobs:
            count = vendor(source, destination)
            print(f"[vendor_shared] {source.relative_to(REPO_ROOT).as_posix()}: copied {count} files to {destination}")
    except (OSError, ValueError) as error:
        print(f"[vendor_shared] error: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
