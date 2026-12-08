#!/usr/bin/env python3
"""Run the quality gates of ``.github/workflows/ci.yml`` locally, in the CI order and with the CI environment.

Usage::

    python .github/skills/run-tests/scripts/ci_gates.py [--only GATES] [--skip GATES] [--fail-fast] [--quiet]
                                                        [--fix] [--list]

The gates are the commands of the two CI jobs: ``ruff-check``, ``ruff-format``, ``pytest``, ``traceability`` and
``evals`` (job ``python``), then ``bicep-build`` and ``bicep-lint`` (job ``bicep``). ``GATES`` accepts gate names and
the groups ``ruff``, ``python`` and ``bicep``, separated by commas.

Like the CI job, every gate runs from the repository root with ``LLM_MODE=offline`` and ``DATA_BACKEND=local``, and
without ``SHIPYARD_E2E``, so no gate needs Azure. Python tools run with the interpreter that runs this script: activate
the virtual environment that has ``requirements-dev.txt`` first. The Bicep CLI comes from ``PATH``, or from the folders
where azd (``~/.azd/bin``) and the Azure CLI (``~/.azure/bin``) install it; its folder is added to ``PATH`` so that
the Bicep tests of the ``pytest`` gate run too.

Exit code: 0 when every selected gate passed, 1 when a gate failed, 2 on a usage error. Works on Windows, macOS and
Linux.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

REPO_ROOT = Path(__file__).resolve().parents[4]
# Versions and environment of .github/workflows/ci.yml (tests/github/test_ci_gates.py keeps them in sync).
CI_PYTHON = "3.12"
CI_BICEP_VERSION = "0.48.1"
CI_ENV = {"LLM_MODE": "offline", "DATA_BACKEND": "local", "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
# Opt-in switch of the cloud tests (tests/e2e); CI never sets it.
CLEARED_ENV = ("SHIPYARD_E2E",)


@dataclass(frozen=True)
class Gate:
    name: str
    job: str
    command: tuple[str, ...]
    discard_stdout: bool = False

    @property
    def ci_command(self) -> str:
        """The command line as the CI workflow writes it."""
        return " ".join(self.command) + (" > /dev/null" if self.discard_stdout else "")


GATES = (
    Gate("ruff-check", "python", ("ruff", "check", ".")),
    Gate("ruff-format", "python", ("ruff", "format", "--check", ".")),
    Gate("pytest", "python", ("python", "-m", "pytest")),
    Gate(
        "traceability",
        "python",
        ("python", "scripts/spec_traceability.py", "--strict", "--json", ".local/ci/traceability.json"),
    ),
    Gate("evals", "python", ("python", "-m", "evals.run_evals", "--out", ".local/ci/evals")),
    Gate("bicep-build", "bicep", ("bicep", "build", "infra/main.bicep", "--stdout"), discard_stdout=True),
    Gate("bicep-lint", "bicep", ("bicep", "lint", "infra/main.bicep")),
)
GROUPS = {
    "ruff": ("ruff-check", "ruff-format"),
    "python": tuple(gate.name for gate in GATES if gate.job == "python"),
    "bicep": tuple(gate.name for gate in GATES if gate.job == "bicep"),
}
FIXES = (("ruff", "check", "--fix", "."), ("ruff", "format", "."))


class Runner(Protocol):
    def __call__(
        self, argv: Sequence[str], *, env: Mapping[str, str], discard_stdout: bool, capture: bool
    ) -> tuple[int, bytes]: ...


class Probe(Protocol):
    def __call__(self, argv: Sequence[str]) -> str | None: ...


class ToolNotFoundError(Exception):
    pass


@dataclass(frozen=True)
class Outcome:
    gate: Gate
    status: str  # PASS, FAIL or SKIP
    seconds: float = 0.0
    detail: str = ""


def run_command(
    argv: Sequence[str], *, env: Mapping[str, str], discard_stdout: bool, capture: bool
) -> tuple[int, bytes]:
    """Run a command from the repository root; with ``capture`` its output is returned instead of printed."""
    stdout = subprocess.DEVNULL if discard_stdout else (subprocess.PIPE if capture else None)
    stderr = None
    if capture:
        stderr = subprocess.PIPE if discard_stdout else subprocess.STDOUT
    completed = subprocess.run(list(argv), cwd=REPO_ROOT, env=dict(env), stdout=stdout, stderr=stderr, check=False)  # noqa: S603
    return completed.returncode, (completed.stderr if discard_stdout else completed.stdout) or b""


def probe_version(argv: Sequence[str]) -> str | None:
    """The first version number that ``argv`` prints, or None."""
    try:
        completed = subprocess.run(list(argv), capture_output=True, timeout=60, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(rb"\d+\.\d+\.\d+", completed.stdout + completed.stderr)
    return match.group().decode() if match else None


def find_bicep(path: str | None = None, home: Path | None = None) -> str | None:
    """The Bicep CLI on ``path`` (default ``PATH``), or where azd or the Azure CLI installs it."""
    found = shutil.which("bicep", path=path)
    if found:
        return found
    name = "bicep.exe" if os.name == "nt" else "bicep"
    home = home or Path.home()
    for folder in (home / ".azd" / "bin", home / ".azure" / "bin"):
        if (folder / name).is_file():
            return str(folder / name)
    return None


def gate_environment(base: Mapping[str, str], bicep: str | None) -> dict[str, str]:
    """The environment of the CI ``python`` job; the Bicep folder is added to PATH for the Bicep tests."""
    env = {key: value for key, value in base.items() if key not in CLEARED_ENV}
    env.update(CI_ENV)
    if bicep and shutil.which("bicep", path=env.get("PATH", "")) is None:
        env["PATH"] = os.pathsep.join(part for part in (str(Path(bicep).parent), env.get("PATH", "")) if part)
    return env


def resolve(command: Sequence[str], bicep: str | None) -> list[str]:
    """Map a CI command line to this machine: Python tools run with this interpreter, Bicep from ``find_bicep``."""
    tool, *args = command
    if tool == "python":
        return [sys.executable, *args]
    if tool == "ruff":
        return [sys.executable, "-m", "ruff", *args]
    if tool == "bicep":
        if bicep is None:
            raise ToolNotFoundError(
                "Bicep CLI not found on PATH, in ~/.azd/bin or in ~/.azure/bin. Install it "
                "(https://learn.microsoft.com/azure/azure-resource-manager/bicep/install) or skip the Bicep gates "
                "with --skip bicep."
            )
        return [bicep, *args]
    raise ValueError(f"unknown tool {tool!r}")


def select(only: str | None, skip: str | None) -> list[Gate]:
    """The gates to run, in CI order. Raises ValueError for an unknown name or an empty selection."""
    names = [gate.name for gate in GATES]

    def expand(value: str | None) -> set[str]:
        chosen: set[str] = set()
        for item in (part.strip() for part in (value or "").split(",")):
            if item in GROUPS:
                chosen.update(GROUPS[item])
            elif item in names:
                chosen.add(item)
            elif item:
                raise ValueError(f"unknown gate {item!r}; choose from {', '.join([*names, *GROUPS])}")
        return chosen

    wanted, skipped = expand(only), expand(skip)
    selected = [gate for gate in GATES if (not wanted or gate.name in wanted) and gate.name not in skipped]
    if not selected:
        raise ValueError("no gate selected")
    return selected


def preflight(selected: Sequence[Gate], bicep: str | None, probe: Probe) -> list[str]:
    """Print the toolchain and return warnings about differences from CI."""
    warnings: list[str] = []
    jobs = {gate.job for gate in selected}
    python_version = platform.python_version()
    print(f"Repository  {REPO_ROOT}")
    print(f"Python      {python_version}  {sys.executable}")
    if not python_version.startswith(f"{CI_PYTHON}."):
        warnings.append(f"CI runs Python {CI_PYTHON}; shipyard-common requires >=3.12,<3.13.")
    if "python" in jobs:
        missing = [module for module in ("ruff", "pytest") if importlib.util.find_spec(module) is None]
        if missing:
            warnings.append(
                f"{' and '.join(missing)} not installed for this interpreter: activate the virtual environment and "
                "run `python -m pip install -r requirements-dev.txt`."
            )
    if bicep:
        version = probe([bicep, "--version"])
        print(f"Bicep       {version or 'unknown version'}  {bicep}")
        if version and version != CI_BICEP_VERSION:
            warnings.append(f"CI uses Bicep {CI_BICEP_VERSION}; other versions can report other diagnostics.")
    else:
        print("Bicep       not found")
        warnings.append("Bicep CLI not found: the Bicep gates fail and the Bicep tests of pytest skip.")
    if any(gate.name == "pytest" for gate in selected):
        node = shutil.which("node")
        if node:
            print(f"Node.js     {probe([node, '--version']) or 'unknown version'}  {node}")
        else:
            print("Node.js     not found")
            warnings.append("Node.js not found: the SPA tests (tests/ui/test_spa_js.py) skip; CI runs them.")
    for warning in warnings:
        print(f"WARNING     {warning}")
    sys.stdout.flush()
    return warnings


def echo(data: bytes) -> None:
    """Write captured output unchanged (it is in the console encoding of the child process)."""
    sys.stdout.flush()
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is None:
        sys.stdout.write(data.decode(errors="replace"))
    else:
        buffer.write(data)
        buffer.flush()


def run_gates(
    selected: Sequence[Gate],
    *,
    env: Mapping[str, str],
    bicep: str | None,
    runner: Runner,
    quiet: bool,
    fail_fast: bool,
) -> list[Outcome]:
    outcomes: list[Outcome] = []
    for index, gate in enumerate(selected, 1):
        if fail_fast and any(outcome.status == "FAIL" for outcome in outcomes):
            outcomes.append(Outcome(gate, "SKIP", detail="--fail-fast"))
            continue
        print(f"\n==> [{index}/{len(selected)}] {gate.name}: {gate.ci_command}", flush=True)
        start = time.monotonic()
        try:
            argv = resolve(gate.command, bicep)
            code, output = runner(argv, env=env, discard_stdout=gate.discard_stdout, capture=quiet)
        except ToolNotFoundError as error:
            print(error, flush=True)
            outcomes.append(Outcome(gate, "FAIL", time.monotonic() - start, "Bicep CLI not found"))
            continue
        except OSError as error:
            print(error, flush=True)
            outcomes.append(Outcome(gate, "FAIL", time.monotonic() - start, type(error).__name__))
            continue
        seconds = time.monotonic() - start
        if code == 0:
            outcomes.append(Outcome(gate, "PASS", seconds))
            continue
        if quiet:
            echo(output)
        outcomes.append(Outcome(gate, "FAIL", seconds, f"exit code {code}"))
    return outcomes


def summary(outcomes: Sequence[Outcome]) -> str:
    width = max(len(outcome.gate.name) for outcome in outcomes)
    lines = ["", "Summary"]
    for outcome in outcomes:
        seconds = f"{outcome.seconds:.1f} s" if outcome.status != "SKIP" else ""
        lines.append(f"  {outcome.status:<4}  {outcome.gate.name:<{width}}  {seconds:>8}  {outcome.detail}".rstrip())
    counts = {status: sum(outcome.status == status for outcome in outcomes) for status in ("PASS", "FAIL", "SKIP")}
    lines.append(f"{counts['PASS']} passed, {counts['FAIL']} failed, {counts['SKIP']} skipped")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, *, runner: Runner = run_command, probe: Probe = probe_version) -> int:
    parser = argparse.ArgumentParser(
        prog="ci_gates.py",
        description="Run the gates of .github/workflows/ci.yml locally (no Azure needed).",
    )
    parser.add_argument("--only", metavar="GATES", help="comma-separated gates or groups (ruff, python, bicep) to run")
    parser.add_argument("--skip", metavar="GATES", help="comma-separated gates or groups to skip")
    parser.add_argument("--fail-fast", action="store_true", help="stop at the first failing gate")
    parser.add_argument("--quiet", action="store_true", help="print the output of failing gates only")
    parser.add_argument("--fix", action="store_true", help="run `ruff check --fix .` and `ruff format .` first")
    parser.add_argument("--list", action="store_true", help="list the gates and exit")
    args = parser.parse_args(argv)
    try:
        selected = select(args.only, args.skip)
    except ValueError as error:
        parser.error(str(error))

    if args.list:
        width = max(len(gate.name) for gate in GATES)
        for gate in GATES:
            print(f"{gate.name:<{width}}  {gate.job:<6}  {gate.ci_command}")
        groups = ", ".join(f"{name} = {'+'.join(members)}" for name, members in GROUPS.items())
        print(f"groups: {groups}")
        return 0

    bicep = find_bicep()
    env = gate_environment(os.environ, bicep)
    preflight(selected, bicep, probe)
    if args.fix:
        for command in FIXES:
            print(f"\n==> fix: {' '.join(command)}", flush=True)
            runner(resolve(command, bicep), env=env, discard_stdout=False, capture=False)

    outcomes = run_gates(selected, env=env, bicep=bicep, runner=runner, quiet=args.quiet, fail_fast=args.fail_fast)
    print(summary(outcomes), flush=True)
    return 1 if any(outcome.status == "FAIL" for outcome in outcomes) else 0


if __name__ == "__main__":
    sys.exit(main())
