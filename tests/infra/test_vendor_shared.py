"""``scripts/vendor_shared.py``: the azd ``prepackage`` hook that vendors the shared core into the function projects."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from tests.infra.support import ALLOWLIST_JSON, REPO_ROOT

SCRIPT = REPO_ROOT / "scripts" / "vendor_shared.py"
SHARED = REPO_ROOT / "src" / "shared" / "shipyard_common"
SEED = REPO_ROOT / "data" / "seed"


def _tree(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def _source_tree(root: Path) -> dict[str, bytes]:
    """The files azd must package: everything except bytecode caches."""
    return {
        name: data
        for name, data in _tree(root).items()
        if "__pycache__" not in name.split("/") and not name.endswith((".pyc", ".pyo"))
    }


def _run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the script like azd does: ``python3 ../../scripts/vendor_shared.py`` with the project folder as cwd."""
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_script_locates_the_repository_from_its_own_path(vendor_shared: ModuleType) -> None:
    """Covers: DEP-01, DEP-03 (VAL-C01)."""
    assert vendor_shared.REPO_ROOT == REPO_ROOT
    assert vendor_shared.SHARED_PACKAGE == SHARED
    assert vendor_shared.SEED_FOLDER == SEED
    assert (SHARED / "__init__.py").is_file()
    assert any(SEED.glob("*.json"))


def test_vendors_the_shared_core_into_the_project_folder(tmp_path: Path) -> None:
    """Covers: DEP-01, DEP-03, NFR-09 (VAL-C01)."""
    project = tmp_path / "yard_tools"
    project.mkdir()

    result = _run(project)

    assert result.returncode == 0, result.stdout + result.stderr
    vendored = project / "shipyard_common"
    expected = _source_tree(SHARED)
    assert _tree(vendored) == expected
    assert "data/wp_allowlist.json" in expected
    assert not any(path.name == "__pycache__" for path in vendored.rglob("*"))
    assert not (project / "data").exists()
    assert f"[vendor_shared] src/shared/shipyard_common: copied {len(expected)} files to " in result.stdout


def test_with_seed_also_vendors_the_seed_data(tmp_path: Path) -> None:
    """Covers: DEP-01, DATA-02, FR-16 (VAL-C01, VAL-U11)."""
    project = tmp_path / "commit_api"
    project.mkdir()

    result = _run(project, "--with-seed")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _tree(project / "shipyard_common") == _source_tree(SHARED)
    seed = _source_tree(SEED)
    assert _tree(project / "data" / "seed") == seed
    assert {"activities.json", "permits.json", "workPackages.json"} <= set(seed)
    assert f"[vendor_shared] data/seed: copied {len(seed)} files to " in result.stdout


def test_stale_copies_are_replaced_and_reruns_are_idempotent(tmp_path: Path) -> None:
    """Covers: DEP-01, DEP-04 (VAL-C01, VAL-C06)."""
    project = tmp_path / "commit_api"
    (project / "shipyard_common" / "__pycache__").mkdir(parents=True)
    (project / "shipyard_common" / "obsolete.py").write_text("STALE = True\n", encoding="utf-8")
    (project / "shipyard_common" / "__pycache__" / "obsolete.cpython-312.pyc").write_bytes(b"\0")
    (project / "data" / "seed").mkdir(parents=True)
    stale_seed = project / "data" / "seed" / "removed.json"
    stale_seed.write_text("[]", encoding="utf-8")
    stale_seed.chmod(stat.S_IREAD)
    (project / "data" / "notes.txt").write_text("kept", encoding="utf-8")
    (project / "function_app.py").write_text("# the service code is never touched\n", encoding="utf-8")

    first = _run(project, "--with-seed")
    second = _run(project, "--with-seed")

    assert first.returncode == 0, first.stdout + first.stderr
    assert second.returncode == 0, second.stdout + second.stderr
    assert second.stdout == first.stdout
    assert _tree(project / "shipyard_common") == _source_tree(SHARED)
    assert _tree(project / "data" / "seed") == _source_tree(SEED)
    assert (project / "data" / "notes.txt").read_text(encoding="utf-8") == "kept"
    assert (project / "function_app.py").is_file()


def test_vendor_skips_bytecode_caches(tmp_path: Path, vendor_shared: ModuleType) -> None:
    """Covers: DEP-01, NFR-09 (VAL-C01)."""
    source = tmp_path / "package"
    (source / "__pycache__").mkdir(parents=True)
    (source / "data" / "__pycache__").mkdir(parents=True)
    (source / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    (source / "data" / "rules.json").write_text("{}", encoding="utf-8")
    (source / "__pycache__" / "module.cpython-312.pyc").write_bytes(b"\0")
    (source / "data" / "__pycache__" / "x.cpython-312.pyc").write_bytes(b"\0")
    (source / "stray.pyc").write_bytes(b"\0")
    (source / "stray.pyo").write_bytes(b"\0")

    count = vendor_shared.vendor(source, tmp_path / "project" / "package")

    assert count == 2
    assert set(_tree(tmp_path / "project" / "package")) == {"module.py", "data/rules.json"}


def test_symlinked_destination_is_replaced_not_followed(tmp_path: Path, vendor_shared: ModuleType) -> None:
    """Covers: DEP-01, DEP-04 (VAL-C06)."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    link = project / "shipyard_common"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("creating symbolic links is not permitted on this machine")

    count = vendor_shared.vendor(SHARED, link)

    assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert not link.is_symlink()
    assert count == len(_source_tree(SHARED))


def test_overlapping_or_missing_folders_are_refused(tmp_path: Path, vendor_shared: ModuleType) -> None:
    """Covers: DEP-01, DEP-04 (VAL-C06)."""
    source = tmp_path / "package"
    (source / "sub").mkdir(parents=True)
    (source / "module.py").write_text("VALUE = 1\n", encoding="utf-8")

    for destination in (source, source / "copy", tmp_path):
        with pytest.raises(ValueError, match="overlap"):
            vendor_shared.vendor(source, destination)
    with pytest.raises(ValueError, match="overlap"):
        vendor_shared.vendor(source / "sub", source)
    with pytest.raises(FileNotFoundError, match="source folder not found"):
        vendor_shared.vendor(tmp_path / "missing", tmp_path / "out")

    assert (source / "module.py").is_file()
    assert not (tmp_path / "out").exists()


def test_main_refuses_the_repository_root_and_reports_errors(
    tmp_path: Path, vendor_shared: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Covers: DEP-01, DEP-03 (VAL-C01)."""
    monkeypatch.setattr(vendor_shared, "REPO_ROOT", tmp_path)
    monkeypatch.chdir(tmp_path)

    assert vendor_shared.main([]) == 2
    assert "not the repository root" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(vendor_shared, "SHARED_PACKAGE", tmp_path / "missing")

    assert vendor_shared.main([]) == 1
    assert "[vendor_shared] error: source folder not found" in capsys.readouterr().out
    assert list(project.iterdir()) == []


def test_vendored_package_is_importable_from_the_project_root(tmp_path: Path) -> None:
    """Covers: DEP-01, NFR-09, SEC-06 (VAL-C01)."""
    project = tmp_path / "yard_tools"
    project.mkdir()
    assert _run(project).returncode == 0

    probe = (
        "import pathlib, shipyard_common.allowlist as allowlist; "
        "print(pathlib.Path(allowlist.__file__).resolve().parent); "
        "print(sorted(allowlist.allowlist()))"
    )
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    result = subprocess.run(
        [sys.executable, "-B", "-c", probe],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    location, keys = result.stdout.splitlines()
    assert Path(location) == (project / "shipyard_common").resolve()
    assert keys == str(sorted(json.loads(ALLOWLIST_JSON.read_text(encoding="utf-8"))))
