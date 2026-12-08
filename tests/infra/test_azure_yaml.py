"""``azure.yaml``, the service projects it points to and the Docker build context (Specification/08 §10.1)."""

from __future__ import annotations

import json
import os
import posixpath
import re
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.infra.support import (
    HOOKS_DIR,
    MAIN_BICEP,
    PARAMETERS_JSON,
    REPO_ROOT,
    bicep_block,
    bicep_files,
    code_block,
    spec_section,
)

AZURE_YAML = REPO_ROOT / "azure.yaml"
VENDOR_SCRIPT = REPO_ROOT / "scripts" / "vendor_shared.py"
SERVICE_PORTS = {"ui": 8000, "orchestrator": 8088, "solver": 8083, "design-agent": 8081, "partners": 8082}
EXTERNAL_INGRESS = {"ui": True, "orchestrator": False, "solver": False, "design-agent": True, "partners": True}


@cache
def _project() -> dict[str, Any]:
    return yaml.safe_load(AZURE_YAML.read_text(encoding="utf-8"))


def _services(host: str) -> dict[str, dict[str, Any]]:
    return {name: service for name, service in _project()["services"].items() if service["host"] == host}


def _dockerfile(service: dict[str, Any]) -> Path:
    return (REPO_ROOT / service["project"] / service["docker"]["path"]).resolve()


def _service_modules(module_file: str) -> dict[str, str]:
    """azd service name -> body of the Bicep module that deploys it with ``module_file`` (with a ``serviceName``)."""
    modules: dict[str, str] = {}
    for path in bicep_files():
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(rf"^module \w+ '[^']*{re.escape(module_file)}' = ", text, re.MULTILINE):
            block = bicep_block(text, match.group())
            service = re.search(r"serviceName: '([\w-]+)'", block)
            if service:
                modules[service.group(1)] = block
            else:
                assert module_file == "container-job.bicep", f"{path.name}: container app module without serviceName"
    return modules


def _container_app_modules() -> dict[str, str]:
    return _service_modules("container-app.bicep")


def _container_job_modules() -> dict[str, str]:
    """Container Apps jobs that azd deploys (``host: containerapp`` with a ``Microsoft.App/jobs`` resource)."""
    return _service_modules("container-job.bicep")


# ---------------------------------------------------------------------------------------------------------------------
# .dockerignore semantics of azd remote builds (moby/patternmatcher, as used by azd's PackRemoteBuildSource)
# ---------------------------------------------------------------------------------------------------------------------


def _ignore_patterns(path: Path) -> list[str]:
    """``ignorefile.ReadAll``: BOM and comment lines dropped, patterns trimmed and cleaned, leading ``/`` removed."""
    patterns: list[str] = []
    for index, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if index == 0:
            line = line.removeprefix("\ufeff")
        if line.startswith("#") or not line.strip():
            continue
        pattern = line.strip()
        invert = pattern.startswith("!")
        pattern = pattern[1:].strip() if invert else pattern
        if pattern:
            pattern = posixpath.normpath(pattern)
            pattern = pattern[1:] if len(pattern) > 1 and pattern.startswith("/") else pattern
        patterns.append(f"!{pattern}" if invert else pattern)
    return patterns


def _compile(pattern: str) -> tuple[str, re.Pattern[str] | None]:
    """``Pattern.compile``: the match type (exact, prefix, suffix, regexp) and the regular expression."""
    regex, kind, position, first = "^", "exact", 0, True
    while position < len(pattern):
        char = pattern[position]
        position += 1
        if char == "*" and pattern[position : position + 1] == "*":
            position += 1
            if pattern[position : position + 1] == "/":
                position += 1
            if position >= len(pattern):
                if kind == "exact":
                    kind = "prefix"
                else:
                    regex, kind = regex + ".*", "regexp"
            else:
                regex, kind = regex + "(.*/)?", "regexp"
            if first:
                kind = "suffix"
        elif char == "*":
            regex, kind = regex + "[^/]*", "regexp"
        elif char == "?":
            regex, kind = regex + "[^/]", "regexp"
        elif char in ".+()|{}$":
            regex += "\\" + char
        elif char == "\\" and position < len(pattern):
            regex, kind = regex + "\\" + pattern[position], "regexp"
            position += 1
        elif char in "[]":
            regex, kind = regex + char, "regexp"
        else:
            regex += char
        first = False
    return kind, re.compile(regex + "$") if kind == "regexp" else None


def _matches(pattern: str, path: str) -> bool:
    kind, regex = _compile(pattern)
    if kind == "exact":
        return path == pattern
    if kind == "prefix":
        return path.startswith(pattern[:-2])
    if kind == "suffix":
        suffix = pattern[2:]
        return path.endswith(suffix) or (suffix.startswith("/") and path == suffix[1:])
    assert regex is not None
    return regex.match(path) is not None


def _excluded(path: str, patterns: list[str]) -> bool:
    """``MatchesOrParentMatches``: True when the context-relative ``path`` is left out of the build context."""
    path = posixpath.normpath(path)
    parents = (posixpath.dirname(path) or ".").split("/")
    matched = False
    for raw in patterns:
        exclusion = raw.startswith("!")
        pattern = raw[1:] if exclusion else raw
        if exclusion != matched:
            continue
        match = _matches(pattern, path)
        if not match and parents != ["."]:
            match = any(_matches(pattern, "/".join(parents[: index + 1])) for index in range(len(parents)))
        if match:
            matched = not exclusion
    return matched


def _context_files(root: Path) -> list[str]:
    files = [root] if root.is_file() else sorted(path for path in root.rglob("*") if path.is_file())
    return [path.relative_to(REPO_ROOT).as_posix() for path in files]


def _copy_sources(dockerfile: Path) -> list[str]:
    sources: list[str] = []
    for line in dockerfile.read_text(encoding="utf-8").splitlines():
        match = re.match(r"\s*(?:COPY|ADD)\s+(.*)$", line)
        if not match or "--from=" in match.group(1):
            continue
        arguments = [argument for argument in match.group(1).split() if not argument.startswith("--")]
        sources += arguments[:-1]
    return sources


# ---------------------------------------------------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------------------------------------------------


def test_azure_yaml_is_the_specified_project() -> None:
    """Covers: DEP-01, CON-04 (VAL-C01)."""
    specified = yaml.safe_load(code_block(spec_section("### 10.1 Services"), "yaml"))

    assert _project() == specified
    assert list(_project()["services"]) == [
        "ui",
        "orchestrator",
        "solver",
        "design-agent",
        "partners",
        "data-seed",
        "yard-tools",
        "commit-api",
    ]


def test_services_point_at_existing_projects() -> None:
    """Covers: DEP-01, CON-02, CON-04 (VAL-C01)."""
    for name, service in _project()["services"].items():
        project = REPO_ROOT / service["project"]
        assert project.is_dir(), name
        assert service["language"] == "python"
        assert (project / "requirements.txt").is_file(), name

    for name, service in _services("containerapp").items():
        assert _dockerfile(service).is_file(), name
        assert (REPO_ROOT / service["project"] / service["docker"]["context"]).resolve() == REPO_ROOT
        assert service["docker"]["remoteBuild"] is True

    for name, service in _services("function").items():
        project = REPO_ROOT / service["project"]
        assert (project / "function_app.py").is_file(), name
        assert (project / "host.json").is_file(), name
        hooks = service["hooks"]["prepackage"]
        assert hooks["posix"]["shell"] == "sh" and hooks["windows"]["shell"] == "pwsh"
        for platform, interpreter in (("posix", "python3"), ("windows", "python")):
            command = hooks[platform]["run"].split()
            assert command[0] == interpreter
            assert (project / command[1]).resolve() == VENDOR_SCRIPT
            assert command[2:] == (["--with-seed"] if name == "commit-api" else [])


def test_global_hooks_are_python_scripts_with_pinned_requirements() -> None:
    """Covers: DEP-03, CON-02, CON-05 (VAL-C01)."""
    project = _project()
    assert project["requiredVersions"]["azd"] == ">= 1.25.0"
    assert set(project["hooks"]) == {"preprovision", "postprovision", "postdown"}

    for hook in project["hooks"].values():
        script = REPO_ROOT / hook["run"]
        assert script.suffix == ".py" and script.is_file()
        assert (script.parent / "requirements.txt").is_file()

    # Service hooks resolve `run` from the service project; azd keeps them inside the project root.
    service_hooks = {
        (name, event): (REPO_ROOT / service["project"] / hook["run"]).resolve()
        for name, service in project["services"].items()
        for event, hook in (service.get("hooks") or {}).items()
        if "run" in hook
    }
    assert service_hooks == {("data-seed", "postdeploy"): HOOKS_DIR / "postdeploy.py"}
    for script in service_hooks.values():
        assert script.is_file() and REPO_ROOT in script.parents
        assert (script.parent / "requirements.txt").is_file(), "azd installs it into infra/hooks/hooks_env"


def test_azd_finds_every_service_resource() -> None:
    """Covers: DEP-01, DEP-04 (VAL-C01, VAL-C06)."""
    main = MAIN_BICEP.read_text(encoding="utf-8")
    bicep = "\n".join(path.read_text(encoding="utf-8") for path in bicep_files())
    bindings = json.loads(PARAMETERS_JSON.read_text(encoding="utf-8"))["parameters"]
    outputs = set(re.findall(r"^output (\w+) ", main, re.MULTILINE))
    modules = _container_app_modules() | _container_job_modules()

    for shared_module in ("shared/container-app.bicep", "shared/container-job.bicep", "tower/function-app.bicep"):
        text = (MAIN_BICEP.parent / "modules" / shared_module).read_text(encoding="utf-8")
        assert "'azd-service-name': serviceName" in text
    for name in _project()["services"]:
        assert f"serviceName: '{name}'" in bicep, name

    assert set(_container_app_modules()).isdisjoint(_container_job_modules())
    assert set(modules) == set(_services("containerapp"))
    for name in modules:
        variable = f"SERVICE_{name.upper().replace('-', '_')}_RESOURCE_EXISTS"
        parameter = [key for key, entry in bindings.items() if entry["value"] == f"${{{variable}=false}}"]
        assert len(parameter) == 1, variable
        assert re.search(rf"exists: {parameter[0]}\b", modules[name] + main), name

    assert "AZURE_RESOURCE_GROUP" in outputs
    for name, service in _project()["services"].items():
        group = re.fullmatch(r"\$\{(\w+)\}", service.get("resourceGroup", "${AZURE_RESOURCE_GROUP}"))
        assert group and group.group(1) in outputs, name
    assert "scope: enclaveRg" in bicep_block(main, "module enclave '")
    assert "scope: partnersRg" in bicep_block(main, "module partners '")


def test_container_apps_listen_on_the_dockerfile_ports_with_the_specified_ingress() -> None:
    """Covers: DEP-01, SEC-09 (VAL-C01, VAL-C02)."""
    modules = _container_app_modules()
    jobs = _container_job_modules()
    assert set(jobs) == {"data-seed"}

    for name, service in _services("containerapp").items():
        dockerfile = _dockerfile(service).read_text(encoding="utf-8")
        if name in jobs:
            # A job has no ingress; it runs to completion.
            assert "targetPort" not in jobs[name] and "EXPOSE" not in dockerfile, name
            continue
        target_port = re.search(r"targetPort: (\d+)", modules[name])
        external = re.search(r"externalIngress: (true|false)\b", modules[name])
        assert target_port and int(target_port.group(1)) == SERVICE_PORTS[name]
        assert external and (external.group(1) == "true") == EXTERNAL_INGRESS[name], name
        assert re.search(rf"^EXPOSE {SERVICE_PORTS[name]}$", dockerfile, re.MULTILINE), name
        assert set(re.findall(r'"--port",\s*"(\d+)"', dockerfile)) <= {str(SERVICE_PORTS[name])}, name


def test_docker_context_excludes_enclave_data_and_local_state() -> None:
    """Covers: SEC-05, SEC-01, DEP-01 (VAL-S01, VAL-C01)."""
    enclave_files = _context_files(REPO_ROOT / "data" / "enclave")
    assert enclave_files
    local_state = [
        ".git/HEAD",
        ".azure/dev/.env",
        ".env",
        ".local/state/runs.json",
        ".venv/pyvenv.cfg",
        "infra/hooks/hooks_env/pyvenv.cfg",
        "infra/main.bicep",
        "tests/infra/test_azure_yaml.py",
        "src/orchestrator/.env",
        "src/ui/shipyard_ui/__pycache__/app.cpython-312.pyc",
        "src/commit_api/shipyard_common/__init__.py",
        "src/commit_api/data/seed/hulls.json",
        "src/yard_tools/shipyard_common/__init__.py",
        "src/yard_tools/.python_packages/lib/site-packages/x.py",
    ]

    for name, service in _services("containerapp").items():
        dockerfile = _dockerfile(service)
        override = dockerfile.with_name(dockerfile.name + ".dockerignore")
        patterns = _ignore_patterns(override if override.is_file() else REPO_ROOT / ".dockerignore")

        assert [path for path in enclave_files if not _excluded(path, patterns)] == [], name
        assert [path for path in local_state if not _excluded(path, patterns)] == [], name
        assert not _excluded(dockerfile.relative_to(REPO_ROOT).as_posix(), patterns), name
        sources = _copy_sources(dockerfile)
        assert sources, name
        for source in sources:
            assert not "data/enclave".startswith(source.rstrip("/")), f"{name} copies {source}"
            files = [
                path
                for path in _context_files(REPO_ROOT / source)
                if "__pycache__" not in path.split("/") and not path.endswith(".pyc")
            ]
            assert files, f"{name}: COPY {source} matches no file"
            assert [path for path in files if _excluded(path, patterns)] == [], f"{name}: COPY {source}"


def test_dockerignore_matcher_follows_moby_semantics() -> None:
    """Covers: SEC-05 (VAL-S01)."""
    patterns = ["data/enclave", "**/__pycache__", "**/*.py[cod]", ".git", "build/**", "*.md", "!README.md"]

    assert _excluded("data/enclave/change-orders/CO-117.json", patterns)
    assert not _excluded("data/enclave-public/x.json", patterns)
    assert not _excluded("data/seed/hulls.json", patterns)
    assert _excluded("__pycache__/x", patterns)
    assert _excluded("src/a/__pycache__/b.txt", patterns)
    assert _excluded("src/a/b.pyc", patterns)
    assert not _excluded("src/a/b.py", patterns)
    assert _excluded(".git/HEAD", patterns)
    assert not _excluded("src/.git/HEAD", patterns)
    assert _excluded("build/out/x", patterns)
    assert _excluded("NOTES.md", patterns)
    assert not _excluded("README.md", patterns)
    assert not _excluded("docs/NOTES.md", patterns)


def test_azure_yaml_validates_against_the_azd_schema() -> None:
    """Covers: DEP-01, CON-04 (VAL-C01)."""
    schema_file = os.environ.get("SHIPYARD_AZD_SCHEMA")
    if not schema_file:
        pytest.skip(
            "opt-in: set SHIPYARD_AZD_SCHEMA to a local copy of "
            "https://raw.githubusercontent.com/Azure/azure-dev/main/schemas/v1.0/azure.yaml.json"
        )
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(Path(schema_file).read_text(encoding="utf-8"))
    validator = jsonschema.validators.validator_for(schema)(schema)

    errors = [
        f"{'/'.join(map(str, error.absolute_path))}: {error.message}" for error in validator.iter_errors(_project())
    ]

    assert errors == []
