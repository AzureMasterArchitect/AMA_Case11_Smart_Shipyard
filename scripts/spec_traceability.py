"""Requirement traceability report (Specification/README.md, "Traceability").

Every automated test names the IDs it covers in its docstring, for example ``Covers: FR-05, SEC-06 (VAL-U02).``

The script reads the requirement IDs (``FR``, ``NFR``, ``SEC``, ``DATA``, ``DEP``, ``CON``) defined in
``Specification/02-requirements.md`` and the validation criteria (``VAL-*``) named in the specifications, collects the
IDs named by every ``test_*`` function under ``tests/`` (a module docstring with ``Covers:`` applies to the tests of
that module that have none), and reports:

* unknown IDs: IDs named by a test that the specifications do not define (always an error);
* uncovered requirements: ``FR``/``NFR``/``SEC``/``DATA``/``DEP`` IDs that no test names. Constraints (``CON``) are
  not required to have tests;
* untraced tests: tests without ``Covers:``.

Usage::

    python scripts/spec_traceability.py [--strict] [--verbose] [--json PATH]

Exit code 0 when there are no unknown IDs; with ``--strict`` uncovered requirements and untraced tests also fail.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS_FILE = Path("Specification/02-requirements.md")
SPEC_DIR = Path("Specification")
TESTS_DIR = Path("tests")

REQUIREMENT_ID = r"(?:FR|NFR|SEC|DATA|DEP|CON)-\d+"
VALIDATION_ID = r"VAL-[A-Z]\d+"
ANY_ID = re.compile(rf"\b(?:{REQUIREMENT_ID}|{VALIDATION_ID})\b")
VALIDATION = re.compile(rf"\b{VALIDATION_ID}\b")
DEFINITION_ROW = re.compile(rf"^\|\s*(~~)?({REQUIREMENT_ID})(?:~~)?\s*\|")
COVERS = re.compile(r"Covers:\s*(.*)", re.DOTALL)
OPTIONAL_PREFIXES = ("CON-",)


@dataclass(frozen=True)
class Requirement:
    id: str
    deprecated: bool
    validations: tuple[str, ...]


@dataclass(frozen=True)
class TracedTest:
    nodeid: str
    ids: tuple[str, ...]


@dataclass
class Report:
    requirements: dict[str, Requirement]
    validations: set[str]
    tests: list[TracedTest]
    untraced: list[str] = field(default_factory=list)

    @property
    def covered_by(self) -> dict[str, list[str]]:
        result: dict[str, list[str]] = {key: [] for key in [*self.requirements, *sorted(self.validations)]}
        for test in self.tests:
            for key in test.ids:
                result.setdefault(key, []).append(test.nodeid)
        return result

    @property
    def unknown(self) -> list[tuple[str, str]]:
        known = set(self.requirements) | self.validations
        return [(test.nodeid, key) for test in self.tests for key in test.ids if key not in known]

    @property
    def deprecated_references(self) -> list[tuple[str, str]]:
        return [
            (test.nodeid, key)
            for test in self.tests
            for key in test.ids
            if key in self.requirements and self.requirements[key].deprecated
        ]

    @property
    def uncovered(self) -> list[str]:
        covered = self.covered_by
        return [
            key
            for key, requirement in self.requirements.items()
            if not requirement.deprecated and not key.startswith(OPTIONAL_PREFIXES) and not covered[key]
        ]

    @property
    def uncovered_validations(self) -> list[str]:
        covered = self.covered_by
        return [key for key in sorted(self.validations) if not covered[key]]

    def failed(self, strict: bool) -> bool:
        if self.unknown or self.deprecated_references:
            return True
        return strict and bool(self.uncovered or self.untraced)

    def to_json(self) -> dict[str, object]:
        covered = self.covered_by
        return {
            "requirements": {
                key: {
                    "deprecated": requirement.deprecated,
                    "validations": list(requirement.validations),
                    "tests": covered[key],
                }
                for key, requirement in self.requirements.items()
            },
            "validations": {key: covered[key] for key in sorted(self.validations)},
            "uncovered": self.uncovered,
            "uncoveredValidations": self.uncovered_validations,
            "unknown": [{"test": nodeid, "id": key} for nodeid, key in self.unknown],
            "deprecatedReferences": [{"test": nodeid, "id": key} for nodeid, key in self.deprecated_references],
            "untraced": self.untraced,
            "tests": len(self.tests) + len(self.untraced),
        }


def read_requirements(path: Path) -> dict[str, Requirement]:
    """Requirement rows of the tables in 02: ``| FR-01 | M | text | VAL-I01, VAL-I03 |``."""
    requirements: dict[str, Requirement] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = DEFINITION_ROW.match(line)
        if not match:
            continue
        key = match.group(2)
        if key in requirements:
            raise ValueError(f"{path}: {key} is defined twice")
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        validations = tuple(VALIDATION.findall(cells[-1])) if len(cells) > 2 else ()
        requirements[key] = Requirement(key, deprecated=bool(match.group(1)), validations=validations)
    if not requirements:
        raise ValueError(f"{path}: no requirement IDs found")
    return requirements


def read_validations(spec_dir: Path) -> set[str]:
    return {key for path in sorted(spec_dir.glob("*.md")) for key in VALIDATION.findall(path.read_text("utf-8"))}


def covers(docstring: str | None) -> tuple[str, ...] | None:
    """IDs after ``Covers:`` in the order they are named, or ``None`` when there is no ``Covers:``."""
    if not docstring:
        return None
    match = COVERS.search(docstring)
    if not match:
        return None
    return tuple(dict.fromkeys(ANY_ID.findall(match.group(1))))


def iter_test_functions(tree: ast.Module) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test"):
            yield node.name, node
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for child in node.body:
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) and child.name.startswith("test"):
                    yield f"{node.name}::{child.name}", child


def read_tests(root: Path, tests_dir: Path) -> tuple[list[TracedTest], list[str]]:
    traced: list[TracedTest] = []
    untraced: list[str] = []
    files = sorted({*tests_dir.rglob("test_*.py"), *tests_dir.rglob("*_test.py")})
    for path in files:
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        module_ids = covers(ast.get_docstring(tree))
        relative = path.relative_to(root).as_posix()
        for name, node in iter_test_functions(tree):
            ids = covers(ast.get_docstring(node))
            if ids is None:
                ids = module_ids
            nodeid = f"{relative}::{name}"
            if ids:
                traced.append(TracedTest(nodeid, ids))
            else:
                untraced.append(nodeid)
    return traced, untraced


def build_report(root: Path = REPO_ROOT) -> Report:
    requirements = read_requirements(root / REQUIREMENTS_FILE)
    validations = read_validations(root / SPEC_DIR)
    tests, untraced = read_tests(root, root / TESTS_DIR)
    return Report(requirements, validations, tests, untraced)


def render(report: Report, verbose: bool = False) -> str:
    covered = report.covered_by
    active = [key for key, requirement in report.requirements.items() if not requirement.deprecated]
    required = [key for key in active if not key.startswith(OPTIONAL_PREFIXES)]
    total_tests = len(report.tests) + len(report.untraced)
    lines = [
        "Requirement traceability",
        f"  requirements: {len(required) - len(report.uncovered)}/{len(required)} covered "
        f"(+ {len(active) - len(required)} constraints, optional)",
        f"  validation criteria: {len(report.validations) - len(report.uncovered_validations)}"
        f"/{len(report.validations)} named by a test",
        f"  tests: {len(report.tests)}/{total_tests} traced",
    ]
    if verbose:
        lines += ["", "| ID | Tests | Validation |", "|---|---|---|"]
        for key in active:
            validations = ", ".join(report.requirements[key].validations) or "-"
            lines.append(f"| {key} | {len(covered[key])} | {validations} |")
    sections = [
        ("Unknown IDs (not defined in the specifications)", [f"{key} in {nodeid}" for nodeid, key in report.unknown]),
        ("Deprecated IDs named by tests", [f"{key} in {nodeid}" for nodeid, key in report.deprecated_references]),
        ("Uncovered requirements", report.uncovered),
        ("Validation criteria without tests", report.uncovered_validations),
        ("Untraced tests (no 'Covers:' docstring)", report.untraced),
    ]
    for title, items in sections:
        if items:
            lines += ["", f"{title}: {len(items)}", *(f"  - {item}" for item in items)]
    return "\n".join(lines)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--strict", action="store_true", help="also fail on uncovered requirements and untraced tests")
    parser.add_argument("--verbose", action="store_true", help="print the coverage of every requirement")
    parser.add_argument("--json", type=Path, help="write the report as JSON to this path")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    report = build_report(args.root)
    print(render(report, args.verbose))
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report.to_json(), indent=2) + "\n", encoding="utf-8")
    return 1 if report.failed(args.strict) else 0


if __name__ == "__main__":
    sys.exit(main())
