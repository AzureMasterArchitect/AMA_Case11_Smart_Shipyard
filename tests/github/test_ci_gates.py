"""The gate runner of the run-tests skill runs exactly the CI gates, locally and without Azure.

Covers: NFR-07, NFR-09, DEP-02 (VAL-S01, VAL-S02).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import pytest

from tests.infra.support import REPO_ROOT, load_module

CI_GATES = REPO_ROOT / ".github" / "skills" / "run-tests" / "scripts" / "ci_gates.py"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
# Steps of ci.yml that prepare the runner instead of checking the code.
SETUP_COMMANDS = ("python -m pip install", "curl ", "chmod ", "sudo ", "bicep --version")
FAKE_BICEP = str(Path("/opt/bicep/bicep"))
RUN = re.compile(r"^(?P<indent>\s*)(?:- )?run: (?P<value>.*)$")


@pytest.fixture(scope="module")
def gates() -> ModuleType:
    return load_module("ci_gates", CI_GATES)


@dataclass
class Call:
    argv: list[str]
    env: dict[str, str]
    discard_stdout: bool
    capture: bool


class FakeRunner:
    """Records the commands; fails those that contain ``fail_on`` and returns an output per command."""

    def __init__(self, fail_on: str | None = None) -> None:
        self.fail_on = fail_on
        self.calls: list[Call] = []

    def __call__(
        self, argv: Sequence[str], *, env: Mapping[str, str], discard_stdout: bool, capture: bool
    ) -> tuple[int, bytes]:
        self.calls.append(Call(list(argv), dict(env), discard_stdout, capture))
        output = f"output of {' '.join(argv[1:])}\n".encode()
        return (1 if self.fail_on in argv else 0), output


def no_version(argv: Sequence[str]) -> str | None:
    return None


def job_lines(text: str) -> dict[str, list[str]]:
    """The lines of every job of the workflow, by job ID."""
    jobs: dict[str, list[str]] = {}
    current: str | None = None
    lines = text.replace("\r\n", "\n").split("\n")
    for line in lines[lines.index("jobs:") + 1 :]:
        match = re.fullmatch(r"  ([\w-]+):\s*", line)
        if match:
            current = match.group(1)
            jobs[current] = []
        elif current:
            jobs[current].append(line)
    return jobs


def run_commands(lines: Sequence[str]) -> list[str]:
    """The commands of the ``run`` steps: single-line values and the lines of ``run: |`` blocks."""
    commands: list[str] = []
    block: int | None = None
    for line in lines:
        if block is not None:
            if line.strip() and len(line) - len(line.lstrip()) > block:
                commands.append(line.strip())
                continue
            block = None
        match = RUN.match(line)
        if match and match.group("value").strip() == "|":
            block = len(match.group("indent"))
        elif match:
            commands.append(match.group("value").strip())
    return commands


def job_env(lines: Sequence[str]) -> dict[str, str]:
    """The ``env`` mapping of a job."""
    env: dict[str, str] = {}
    start = lines.index("    env:")
    for line in lines[start + 1 :]:
        match = re.fullmatch(r"      (\w+): (.+)", line)
        if not match:
            break
        env[match.group(1)] = match.group(2).strip().strip('"')
    return env


def test_gates_are_the_commands_of_the_ci_workflow(gates: ModuleType) -> None:
    jobs = job_lines(CI_WORKFLOW.read_text(encoding="utf-8"))
    assert set(jobs) == {"python", "bicep"}, "a new CI job needs its gates in ci_gates.py"
    expected = [
        (job, command)
        for job in ("python", "bicep")
        for command in run_commands(jobs[job])
        if not command.startswith(SETUP_COMMANDS)
    ]
    assert [(gate.job, gate.ci_command) for gate in gates.GATES] == expected


def test_environment_and_tool_versions_match_the_ci_workflow(gates: ModuleType) -> None:
    jobs = job_lines(CI_WORKFLOW.read_text(encoding="utf-8"))
    assert job_env(jobs["python"]) == gates.CI_ENV
    assert job_env(jobs["bicep"]) == {"BICEP_VERSION": f"v{gates.CI_BICEP_VERSION}"}
    assert f'python-version: "{gates.CI_PYTHON}"' in "\n".join(jobs["python"])
    shared = tomllib.loads((REPO_ROOT / "src" / "shared" / "pyproject.toml").read_text(encoding="utf-8"))
    assert shared["project"]["requires-python"] == f">={gates.CI_PYTHON},<3.13"
    assert gates.REPO_ROOT == REPO_ROOT


def test_selection_by_gate_group_and_skip_keeps_the_ci_order(gates: ModuleType) -> None:
    def names(only: str | None, skip: str | None) -> list[str]:
        return [gate.name for gate in gates.select(only, skip)]

    assert names(None, None) == [gate.name for gate in gates.GATES]
    assert names("ruff", None) == ["ruff-check", "ruff-format"]
    assert names("bicep-lint, pytest", None) == ["pytest", "bicep-lint"]
    assert names(None, "bicep") == ["ruff-check", "ruff-format", "pytest", "traceability", "evals"]
    assert names("python", "ruff,evals") == ["pytest", "traceability"]


def test_unknown_or_empty_selection_is_a_usage_error(gates: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (["--only", "nope"], ["--only", "ruff", "--skip", "ruff"]):
        with pytest.raises(SystemExit) as raised:
            gates.main(argv, runner=FakeRunner(), probe=no_version)
        assert raised.value.code == 2
    err = capsys.readouterr().err
    assert "unknown gate 'nope'" in err
    assert "no gate selected" in err


def test_every_gate_runs_in_ci_order_with_the_ci_environment(
    gates: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gates, "find_bicep", lambda: FAKE_BICEP)
    monkeypatch.setenv("SHIPYARD_E2E", "1")
    monkeypatch.setenv("LLM_MODE", "online")
    runner = FakeRunner()

    assert gates.main([], runner=runner, probe=lambda argv: gates.CI_BICEP_VERSION) == 0

    argvs = [call.argv for call in runner.calls]
    assert argvs[0] == [sys.executable, "-m", "ruff", "check", "."]
    assert argvs[2] == [sys.executable, "-m", "pytest"]
    assert argvs[5] == [FAKE_BICEP, "build", "infra/main.bicep", "--stdout"]
    assert len(argvs) == len(gates.GATES)
    assert [call.discard_stdout for call in runner.calls] == [gate.discard_stdout for gate in gates.GATES]
    for call in runner.calls:
        assert call.env["LLM_MODE"] == "offline"
        assert call.env["DATA_BACKEND"] == "local"
        assert "SHIPYARD_E2E" not in call.env
        assert not call.capture
    out = capsys.readouterr().out
    assert "WARNING     CI uses Bicep" not in out
    assert out.rstrip().endswith("7 passed, 0 failed, 0 skipped")


def test_a_failing_gate_fails_the_run_after_every_gate_ran(
    gates: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gates, "find_bicep", lambda: FAKE_BICEP)
    runner = FakeRunner(fail_on="pytest")

    assert gates.main([], runner=runner, probe=no_version) == 1

    assert len(runner.calls) == len(gates.GATES)
    out = capsys.readouterr().out
    assert re.search(r"FAIL\s+pytest\s+[\d.]+ s\s+exit code 1", out)
    assert "6 passed, 1 failed, 0 skipped" in out


def test_fail_fast_skips_the_gates_after_a_failure(
    gates: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gates, "find_bicep", lambda: FAKE_BICEP)
    runner = FakeRunner(fail_on="format")

    assert gates.main(["--fail-fast"], runner=runner, probe=no_version) == 1

    assert len(runner.calls) == 2
    out = capsys.readouterr().out
    assert re.search(r"SKIP\s+bicep-lint\s+--fail-fast", out)
    assert "1 passed, 1 failed, 5 skipped" in out


def test_quiet_prints_the_output_of_failing_gates_only(
    gates: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gates, "find_bicep", lambda: FAKE_BICEP)
    runner = FakeRunner(fail_on="lint")

    assert gates.main(["--quiet", "--only", "bicep"], runner=runner, probe=no_version) == 1

    assert all(call.capture for call in runner.calls)
    out = capsys.readouterr().out
    assert "output of lint infra/main.bicep" in out
    assert "output of build" not in out


def test_fix_runs_the_ruff_fixes_before_the_gates(gates: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gates, "find_bicep", lambda: None)
    runner = FakeRunner()

    assert gates.main(["--fix", "--only", "ruff"], runner=runner, probe=no_version) == 0

    assert [call.argv[3:] for call in runner.calls] == [
        ["check", "--fix", "."],
        ["format", "."],
        ["check", "."],
        ["format", "--check", "."],
    ]


def test_missing_bicep_fails_the_bicep_gates_with_a_hint(
    gates: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gates, "find_bicep", lambda: None)
    runner = FakeRunner()

    assert gates.main(["--only", "bicep"], runner=runner, probe=no_version) == 1

    assert runner.calls == []
    out = capsys.readouterr().out
    assert "WARNING     Bicep CLI not found" in out
    assert "--skip bicep" in out
    assert re.search(r"FAIL\s+bicep-build\s+[\d.]+ s\s+Bicep CLI not found", out)
    assert "0 passed, 2 failed, 0 skipped" in out


def test_gate_environment_clears_the_cloud_switch_and_adds_the_bicep_folder(gates: ModuleType, tmp_path: Path) -> None:
    bicep = tmp_path / ".azd" / "bin" / "bicep"
    empty = str(tmp_path / "empty")
    env = gates.gate_environment({"PATH": empty, "SHIPYARD_E2E": "1", "LLM_MODE": "online", "OTHER": "x"}, str(bicep))
    assert env == {
        "PATH": os.pathsep.join([str(bicep.parent), empty]),
        "LLM_MODE": "offline",
        "DATA_BACKEND": "local",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "OTHER": "x",
    }

    on_path = tmp_path / "bin"
    on_path.mkdir()
    tool = on_path / ("bicep.exe" if os.name == "nt" else "bicep")
    tool.write_text("")
    tool.chmod(0o755)
    assert gates.gate_environment({"PATH": str(on_path)}, str(bicep))["PATH"] == str(on_path)
    assert gates.gate_environment({"PATH": empty}, None)["PATH"] == empty


def test_find_bicep_falls_back_to_the_azd_and_azure_cli_folders(gates: ModuleType, tmp_path: Path) -> None:
    name = "bicep.exe" if os.name == "nt" else "bicep"
    empty = str(tmp_path / "empty")
    assert gates.find_bicep(path=empty, home=tmp_path) is None

    for folder in (".azure", ".azd"):
        (tmp_path / folder / "bin").mkdir(parents=True)
        (tmp_path / folder / "bin" / name).write_text("")
        assert gates.find_bicep(path=empty, home=tmp_path) == str(tmp_path / folder / "bin" / name)


def test_list_runs_from_any_folder_and_shows_every_gate(gates: ModuleType, tmp_path: Path) -> None:
    completed = subprocess.run(
        [sys.executable, str(CI_GATES), "--list"], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert completed.returncode == 0, completed.stderr
    for gate in gates.GATES:
        assert gate.ci_command in completed.stdout
    assert "groups: ruff = ruff-check+ruff-format" in completed.stdout
