"""``scripts/spec_traceability.py``: the traceability convention of Specification/README.md."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

REQUIREMENTS = """\
| ID | Priority | Requirement | Validation |
|---|---|---|---|
| FR-01 | M | Start a run. | VAL-I01, VAL-U01 |
| ~~FR-02~~ | M | Deprecated, replaced by FR-03. | VAL-U01 |
| FR-03 | M | Not tested yet. | VAL-U02 |
| CON-01 | Everything is in English. |
"""

TESTS = '''\
"""Module docstring. Covers: FR-01 (VAL-I01)."""


def test_named():
    """Covers: FR-01, FR-01 (VAL-U01)."""


def test_inherits_the_module_ids():
    pass


def test_unknown():
    """Covers: FR-99 (VAL-Z09)."""


def test_deprecated():
    """Covers: FR-02."""


class TestGroup:
    def test_method(self):
        """Covers: CON-01."""


def helper():
    """Covers: FR-03."""
'''


@pytest.fixture(scope="module")
def traceability() -> ModuleType:
    spec = importlib.util.spec_from_file_location("spec_traceability", REPO_ROOT / "scripts/spec_traceability.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def make_repo(root: Path, tests: str = TESTS) -> Path:
    (root / "Specification").mkdir(parents=True)
    (root / "Specification/02-requirements.md").write_text(REQUIREMENTS)
    (root / "Specification/12-validation.md").write_text("| VAL-U03 | Not referenced by any requirement. |\n")
    (root / "tests/unit").mkdir(parents=True)
    (root / "tests/unit/test_sample.py").write_text(tests)
    (root / "tests/unit/support.py").write_text('def test_not_collected():\n    """Covers: FR-77."""\n')
    return root


def test_the_repository_is_fully_traced(traceability: ModuleType) -> None:
    """Every requirement has a test and every test names IDs the specifications define.

    Covers: CON-07, NFR-09 (VAL-S02).
    """
    report = traceability.build_report(REPO_ROOT)
    assert report.unknown == []
    assert report.deprecated_references == []
    assert report.untraced == []
    assert report.uncovered == []
    assert report.failed(strict=True) is False


def test_report_finds_unknown_deprecated_uncovered_and_untraced(traceability: ModuleType, tmp_path: Path) -> None:
    """Covers: CON-07 (VAL-S02)."""
    report = traceability.build_report(make_repo(tmp_path))

    assert set(report.requirements) == {"FR-01", "FR-02", "FR-03", "CON-01"}
    assert report.requirements["FR-02"].deprecated is True
    assert report.requirements["FR-01"].validations == ("VAL-I01", "VAL-U01")
    assert report.requirements["CON-01"].validations == ()
    assert report.validations == {"VAL-I01", "VAL-U01", "VAL-U02", "VAL-U03"}

    ids = {test.nodeid.split("::", 1)[1]: test.ids for test in report.tests}
    assert ids == {
        "test_named": ("FR-01", "VAL-U01"),
        "test_inherits_the_module_ids": ("FR-01", "VAL-I01"),
        "test_unknown": ("FR-99", "VAL-Z09"),
        "test_deprecated": ("FR-02",),
        "TestGroup::test_method": ("CON-01",),
    }
    assert report.unknown == [
        ("tests/unit/test_sample.py::test_unknown", "FR-99"),
        ("tests/unit/test_sample.py::test_unknown", "VAL-Z09"),
    ]
    assert report.deprecated_references == [("tests/unit/test_sample.py::test_deprecated", "FR-02")]
    assert report.uncovered == ["FR-03"], "deprecated IDs and constraints are not required"
    assert report.uncovered_validations == ["VAL-U02", "VAL-U03"]
    assert report.untraced == []
    assert report.failed(strict=False) is True


def test_exit_codes_and_json(traceability: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Covers: CON-07 (VAL-S02)."""
    clean = (
        '"""Covers: FR-01, FR-03 (VAL-I01)."""\n\n\ndef test_one():\n    pass\n\n\ndef test_two():\n    """No IDs."""\n'
    )
    root = make_repo(tmp_path / "clean", tests=clean)
    out = tmp_path / "report.json"

    assert traceability.main(["--root", str(root), "--json", str(out), "--verbose"]) == 0
    text = capsys.readouterr().out
    assert "requirements: 2/2 covered (+ 1 constraints, optional)" in text
    assert "| FR-01 | 2 | VAL-I01, VAL-U01 |" in text
    report = json.loads(out.read_text())
    assert report["requirements"]["FR-03"]["tests"] == [
        "tests/unit/test_sample.py::test_one",
        "tests/unit/test_sample.py::test_two",
    ]
    assert (report["unknown"], report["untraced"], report["tests"]) == ([], [], 2)

    untraced = clean.replace('"""Covers: FR-01, FR-03 (VAL-I01)."""', '"""Sample tests."""')
    root = make_repo(tmp_path / "untraced", tests=untraced)
    assert traceability.main(["--root", str(root)]) == 0
    assert traceability.main(["--root", str(root), "--strict"]) == 1
    text = capsys.readouterr().out
    assert "Untraced tests (no 'Covers:' docstring): 2" in text
    assert "Uncovered requirements: 2" in text

    assert traceability.main(["--root", str(make_repo(tmp_path / "unknown"))]) == 1
    assert "FR-99 in tests/unit/test_sample.py::test_unknown" in capsys.readouterr().out


def test_duplicate_or_missing_definitions_are_errors(traceability: ModuleType, tmp_path: Path) -> None:
    """Covers: CON-07 (VAL-S02)."""
    spec = tmp_path / "02.md"
    spec.write_text(REQUIREMENTS + "| FR-01 | S | Again. | VAL-I01 |\n")
    with pytest.raises(ValueError, match="FR-01 is defined twice"):
        traceability.read_requirements(spec)
    spec.write_text("# No tables\n")
    with pytest.raises(ValueError, match="no requirement IDs"):
        traceability.read_requirements(spec)
