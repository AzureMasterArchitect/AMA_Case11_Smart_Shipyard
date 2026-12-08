"""Bicep sources against Specification/08: CLI build and lint (when installed) and static conformance checks."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from types import ModuleType

import pytest

from tests.infra.support import (
    INFRA_DIR,
    MAIN_BICEP,
    MODULES_DIR,
    PARAMETERS_JSON,
    REPO_ROOT,
    backticked,
    bicep_block,
    bicep_env,
    bicep_files,
    code_block,
    spec_section,
    table_rows,
)

BICEP = shutil.which("bicep")
DIAGNOSTIC = re.compile(r"\(\d+,\d+\) : (Error|Warning|Info) ([\w-]+): (.*)")
GUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
# GUID literals that are not role definitions: Microsoft Graph's application ID and its delegated User.Read scope.
NON_ROLE_GUIDS = {"00000003-0000-0000-c000-000000000000", "e1fe6dd8-ba31-4d61-89e7-88639da4683d"}
COMMON_SETTINGS = {"APPLICATIONINSIGHTS_CONNECTION_STRING", "AZURE_TENANT_ID", "AZURE_CLIENT_ID"}
# Reserved words of Azure resource names, as the azd preflight check `reserved_resource_names` applies them (08 §2.2).
RESERVED_NAMES = frozenset(
    "ACCESS APP_BROWSERS APP_CODE APP_DATA APP_GLOBALRESOURCES APP_LOCALRESOURCES APP_THEMES APP_WEBREFERENCES "
    "AZURE BING BIZSPARK BIZTALK CORTANA DIRECTX DOTNET DYNAMICS EXCEL EXCHANGE FOREFRONT GROOVE HOLOLENS HYPERV "
    "KINECT LYNC MSDN O365 OFFICE OFFICE365 ONEDRIVE ONENOTE OUTLOOK POWERPOINT SHAREPOINT SKYPE VISIO VISUALSTUDIO "
    "WEB.CONFIG XBOX".split()
)
RESERVED_SUBSTRINGS = ("MICROSOFT", "WINDOWS")
RESERVED_PREFIX = "LOGIN"
# Types whose names ARM accepts with reserved words; azd >= 1.24.2 skips them (azure-dev #7819). The private DNS zone
# names are mandated by Private Link, e.g. privatelink.database.windows.net.
AZD_EXEMPT_TYPES = ("Microsoft.Network/privateDnsZones",)
RESOURCE = re.compile(r"^resource \w+ '(?P<type>[^'@]+)@[^']+' = (?P<value>.*)$", re.MULTILINE)
EXISTING = re.compile(r"^resource \w+ '(?P<type>[^'@]+)@[^']+' existing = (?:if \(.+\) )?\{$", re.MULTILINE)
LOOP = re.compile(r"^  for (?P<item>\w+) in (?P<items>\w+): \{$", re.MULTILINE)
BLOCK_END = re.compile(r"^[}\]]", re.MULTILINE)


def _main() -> str:
    return MAIN_BICEP.read_text(encoding="utf-8")


def _module_text(relative: str) -> str:
    return (MODULES_DIR / relative).read_text(encoding="utf-8")


def _diagnostics(output: str) -> list[str]:
    return [" ".join(match) for match in DIAGNOSTIC.findall(output)]


def _bicep(*args: str) -> subprocess.CompletedProcess[str]:
    assert BICEP is not None
    return subprocess.run([BICEP, *args], capture_output=True, text=True, timeout=600, check=False)


def _restore_or_skip() -> None:
    restore = _bicep("restore", str(MAIN_BICEP))
    if restore.returncode != 0:
        pytest.skip(f"the Microsoft Graph extension cannot be restored (offline?): {restore.stderr.strip()[:300]}")


def _reserved_words(name: str) -> list[str]:
    """Reserved words in the last segment of a resource name (``<parent>/<child>``), as azd reports them."""
    segment = name.rsplit("/", 1)[-1].upper()
    if segment in RESERVED_NAMES:
        return [segment]
    words = [RESERVED_PREFIX] if segment.startswith(RESERVED_PREFIX) else []
    return words + [word for word in RESERVED_SUBSTRINGS if word in segment]


def _spec_outputs() -> list[str]:
    rows = table_rows(spec_section("## 9. Outputs"))
    return [name for row in rows for name in backticked(row[0])]


def _bicep_outputs(text: str) -> list[str]:
    return re.findall(r"^output (\w+) ", text, re.MULTILINE)


def _bicep_params() -> dict[str, str | None]:
    """Parameter name -> default value as azd writes it (quotes removed), or None without a default."""
    params: dict[str, str | None] = {}
    for name, default in re.findall(r"^param (\w+) \w+(?: = (.+))?$", _main(), re.MULTILINE):
        params[name] = default.strip("'") if default else None
    return params


def _azd_variable(parameter: str) -> str:
    """The azd environment variable naming convention of main.parameters.json."""
    special = {
        "environmentName": "AZURE_ENV_NAME",
        "location": "AZURE_LOCATION",
        "principalId": "AZURE_PRINCIPAL_ID",
        "principalType": "AZURE_PRINCIPAL_TYPE",
    }
    if parameter in special:
        return special[parameter]
    snake = re.sub(r"(?<!^)(?=[A-Z])", "_", parameter).upper()
    if parameter.endswith("Exists"):
        return f"SERVICE_{snake.removesuffix('_EXISTS')}_RESOURCE_EXISTS"
    return snake


@pytest.mark.skipif(BICEP is None, reason="the Bicep CLI is not installed")
def test_bicep_build_and_lint_report_no_diagnostics() -> None:
    """Covers: DEP-02, CON-04 (VAL-S01)."""
    _restore_or_skip()

    build = _bicep("build", str(MAIN_BICEP), "--stdout", "--no-restore")
    lint = _bicep("lint", str(MAIN_BICEP), "--no-restore")

    assert build.returncode == 0, build.stderr
    assert _diagnostics(build.stderr) == []
    assert lint.returncode == 0, lint.stdout + lint.stderr
    assert _diagnostics(lint.stdout + lint.stderr) == []
    template = json.loads(build.stdout)
    assert template["$schema"].endswith("/subscriptionDeploymentTemplate.json#")
    assert list(template["outputs"]) == _spec_outputs()
    assert '"microsoftGraphV1"' in build.stdout  # the Entra application modules use the Graph extension


@pytest.mark.skipif(BICEP is None, reason="the Bicep CLI is not installed")
def test_predicted_resource_names_pass_the_azd_reserved_name_check(tmp_path: Path) -> None:
    """Covers: DEP-01, DEP-02 (VAL-S01, VAL-C01)."""
    _restore_or_skip()
    # As azd's preflight does: the resolved parameters in a temporary .bicepparam file, then `bicep snapshot`.
    parameters = tmp_path / "preflight.bicepparam"
    parameters.write_text(
        f"using '{Path(os.path.relpath(MAIN_BICEP, tmp_path)).as_posix()}'\n"
        "param environmentName = 'shipyard'\n"
        "param location = 'japaneast'\n"
        f"param principalId = '{uuid.uuid4()}'\n",
        encoding="utf-8",
    )

    snapshot = _bicep("snapshot", str(parameters), "--subscription-id", str(uuid.uuid4()), "--location", "japaneast")

    assert snapshot.returncode == 0, snapshot.stdout + snapshot.stderr
    resources = json.loads((tmp_path / "preflight.snapshot.json").read_text(encoding="utf-8"))["predictedResources"]
    names = {
        f"{resource['type']} {resource.get('name')}": resource.get("name") or ""
        for resource in resources
        if not any(resource["type"].lower().startswith(exempt.lower()) for exempt in AZD_EXEMPT_TYPES)
    }
    types = {resource["type"] for resource in resources}
    assert "Microsoft.Sql/servers/firewallRules" not in types, "the SQL server has no public endpoint (SEC-10)"
    assert {
        "Microsoft.Network/privateEndpoints",
        "Microsoft.Network/privateDnsZones",
        "Microsoft.Network/networkSecurityPerimeters",
        "Microsoft.Network/networkSecurityPerimeters/resourceAssociations",
        "Microsoft.App/jobs",
    } <= types
    assert "Microsoft.Network/publicIPAddresses" not in types, "a public IP is often forbidden by Azure Policy"
    # Names that are still expressions (the guid() names of role assignments) are skipped, as azd does.
    violations = {key: _reserved_words(name) for key, name in names.items() if not name.startswith("[")}
    assert {key: words for key, words in violations.items() if words} == {}


def test_declared_resource_names_contain_no_reserved_words() -> None:
    """Covers: DEP-01, DEP-02 (VAL-S01, VAL-C01)."""
    literals: dict[str, str] = {}
    for path in bicep_files():
        text = path.read_text(encoding="utf-8")
        # Resources that the template creates; `existing` references are not matched.
        for declaration in RESOURCE.finditer(text):
            if declaration.group("type").startswith("Microsoft.Graph/"):
                continue  # Graph objects have no ARM resource name
            value = declaration.group("value")
            end = BLOCK_END.search(text, declaration.end())
            assert value.endswith(("{", "[")) and end, f"{path.name}: {declaration.group()}"
            body = text[declaration.end() : end.start()]
            # A multi-line `[ for ...: {` loop indents the resource body one level deeper.
            indent = "    " if value == "[" else "  "
            name = re.search(rf"^{indent}name: (.+)$", body, re.MULTILINE)
            assert name, f"{path.name}: {declaration.group()} has no name"
            if name.group(1).startswith("'"):
                # An interpolation stands for unknown text; the literal parts alone must not be reserved words.
                literals[f"{path.name}: {name.group(1)}"] = re.sub(r"\$\{[^}]*\}", "-", name.group(1).strip("'"))

    assert "private-endpoint.bicep: 'default'" in literals
    assert {where: _reserved_words(literal) for where, literal in literals.items() if _reserved_words(literal)} == {}


def test_existing_references_do_not_redeclare_resources_of_the_same_file() -> None:
    """Covers: DEP-01, DEP-02 (VAL-S01).

    Symbolic-name templates (languageVersion 2.0) keep ``existing`` references, and ARM rejects a template that also
    deploys the referenced resource ("defined multiple times in a template"); reference the deployed symbol instead.
    """
    clashes: list[str] = []
    for path in bicep_files():
        text = path.read_text(encoding="utf-8")
        deployed: set[tuple[str, str]] = set()
        for declaration in RESOURCE.finditer(text):
            if declaration.group("type").startswith("Microsoft.Graph/"):
                continue  # Graph objects have no ARM resource name
            body = text[declaration.end() : BLOCK_END.search(text, declaration.end()).start()]
            indent = "    " if declaration.group("value") == "[" else "  "
            name = re.search(rf"^{indent}name: (.+)$", body, re.MULTILINE).group(1)
            names = [name.strip("'")]
            loop = LOOP.search(body)
            if loop and name == loop.group("item") and f"var {loop.group('items')} = [" in text:
                names = re.findall(r"'([^']+)'", bicep_block(text, f"var {loop.group('items')} = ["))
            deployed.update((declaration.group("type"), item) for item in names)
        for reference in EXISTING.finditer(text):
            body = text[reference.end() : BLOCK_END.search(text, reference.end()).start()]
            name = re.search(r"^  name: (.+)$", body, re.MULTILINE)
            if name and (reference.group("type"), name.group(1).strip("'")) in deployed:
                clashes.append(f"{path.name}: {reference.group()} {name.group(1)}")

    assert clashes == []


def test_bicepconfig_is_the_specified_configuration() -> None:
    """Covers: DEP-02, SEC-01 (VAL-S01)."""
    expected = json.loads(code_block(spec_section("### 1.1 `bicepconfig.json`"), "json"))
    actual = json.loads((INFRA_DIR / "bicepconfig.json").read_text(encoding="utf-8"))

    assert actual == expected


def test_specified_files_exist_and_every_module_is_used() -> None:
    """Covers: DEP-01, DEP-02, CON-04 (VAL-S01)."""
    for row in table_rows(spec_section("## 1. File layout")):
        folder: Path | None = None
        for token in backticked(row[0]):
            path = REPO_ROOT / token if "/" in token or folder is None else folder / token
            folder = path.parent
            assert path.is_file(), f"08 §1 lists {path.relative_to(REPO_ROOT)}"

    reachable: set[Path] = set()
    pending = [MAIN_BICEP]
    while pending:
        current = pending.pop()
        if current in reachable:
            continue
        reachable.add(current)
        text = current.read_text(encoding="utf-8")
        references = re.findall(r"^module \w+ '([^']+)'", text, re.MULTILINE)
        references += re.findall(r"^import .+ from '([^']+)'", text, re.MULTILINE)
        loaded = re.findall(r"load(?:Text|Json)Content\('([^']+)'\)", text)
        for reference in references:
            target = (current.parent / reference).resolve()
            assert target.is_file(), f"{current.name} references missing {reference}"
            pending.append(target)
        for reference in loaded:
            assert (current.parent / reference).resolve().is_file(), f"{current.name} loads missing {reference}"
    assert sorted(reachable) == [path.resolve() for path in bicep_files()]


def test_main_parameters_bind_every_parameter_as_specified() -> None:
    """Covers: DEP-01, NFR-08 (VAL-C01)."""
    bindings = {
        name: entry["value"]
        for name, entry in json.loads(PARAMETERS_JSON.read_text(encoding="utf-8"))["parameters"].items()
    }
    params = _bicep_params()
    assert list(bindings) == list(params)

    for name, binding in bindings.items():
        match = re.fullmatch(r"\$\{(\w+)(?:=(.*))?\}", binding)
        assert match, f"{name}: {binding} is not an azd ${{VARIABLE}} binding"
        assert match.group(1) == _azd_variable(name)
        assert match.group(2) == params[name], f"{name}: azd default differs from the Bicep default"

    specified: list[str] = []
    for row in table_rows(spec_section("### 2.1 Parameters")):
        names = [token for token in backticked(row[0]) if re.fullmatch(r"[a-z]\w+", token)]
        defaults = [token.strip("'") for token in backticked(row[2])]
        templates = [token for token in backticked(row[3]) if token.startswith("${")]
        specified += names
        for index, name in enumerate(names):
            default = (defaults[index] if len(defaults) == len(names) else defaults[0]) if defaults else None
            assert params[name] == default, f"{name}: default differs from 08 §2.1"
            if len(templates) == len(names):
                expected = templates[index]
            elif "<X>" in templates[0]:
                expected = templates[0].replace("<X>", _azd_variable(name).split("_")[1])
            elif index == 0:
                expected = templates[0]
            else:
                expected = f"${{{_azd_variable(name)}={default}}}"
            assert bindings[name] == expected
    assert sorted(specified) == sorted(params)


def test_outputs_are_the_specified_outputs_and_contain_no_secrets() -> None:
    """Covers: DEP-01, SEC-01 (VAL-S01, VAL-C01)."""
    text = _main()
    outputs = _bicep_outputs(text)

    assert outputs == _spec_outputs()
    assert len(outputs) == len(set(outputs)) == 49
    assert not re.search(r"listKeys|listConnectionStrings|@secure\(\)\s*output", text)
    output_lines = [line for line in text.splitlines() if line.startswith("output ")]
    assert all(" string = " in line for line in output_lines)


def test_hooks_read_only_outputs_of_main_bicep(
    postprovision: ModuleType, postdeploy: ModuleType, postdown: ModuleType
) -> None:
    """Covers: DATA-01, DEP-05 (VAL-C01, VAL-C07)."""
    outputs = set(_bicep_outputs(_main()))
    azd_values = {"AZURE_SUBSCRIPTION_ID", "AZURE_ENV_NAME", "AZURE_PRINCIPAL_ID", "AZURE_PRINCIPAL_TYPE"}

    assert set(postprovision.REQUIRED_OUTPUTS) - azd_values <= outputs
    assert set(postdeploy.REQUIRED_OUTPUTS) - azd_values <= outputs
    assert {"ENTRA_MODE", "SEARCH_INDEX", "UI_URL", "ENTRA_APP_UNIQUE_NAMES", "AZURE_TENANT_ID"} <= outputs
    assert "ENTRA_APP_UNIQUE_NAMES" in Path(postdown.__file__).read_text(encoding="utf-8")


def test_role_definitions_are_exactly_the_rbac_matrix() -> None:
    """Covers: SEC-01, SEC-02, SEC-05 (VAL-S01, VAL-C02)."""
    section = spec_section("## 4. Role assignments")
    specified = set(re.findall(GUID, section))
    used = {guid for path in bicep_files() for guid in re.findall(rf"'({GUID})'", path.read_text(encoding="utf-8"))}

    assert len(specified) == 16
    assert used - NON_ROLE_GUIDS == specified


def test_cosmos_containers_match_the_shared_store() -> None:
    """Covers: DATA-01, DATA-02 (VAL-U11)."""
    from shipyard_common import store

    block = re.search(r"var containers = \[(.*?)\n\]", _module_text("tower/cosmos.bicep"), re.DOTALL)
    assert block
    containers = re.findall(r"\{ name: '(\w+)', partitionKey: '([/\w]+)' \}", block.group(1))

    assert dict(containers) == store.CONTAINERS
    assert [name for name, _ in containers] == list(store.CONTAINERS)


def test_orchestrator_identities_reach_models_prompt_shields_and_key_vault(monkeypatch: pytest.MonkeyPatch) -> None:
    """Covers: SEC-02, SEC-07, FR-19 (VAL-C02)."""
    from shipyard_common.config import Settings

    main = _main()
    roles = dict(re.findall(rf"^\s+(\w+): '({GUID})'$", _module_text("shared/types.bicep"), re.MULTILINE))
    matrix = {row[0]: row for row in table_rows(spec_section("## 4. Role assignments"))}
    assert roles["cognitiveServicesOpenAIUser"] in matrix["R09"][2]
    assert roles["cognitiveServicesUser"] in matrix["R10"][2]
    assert roles["keyVaultSecretsUser"] in matrix["R13"][2]

    # R09/R10/R11 on the tower Foundry resource that AZURE_OPENAI_ENDPOINT and CONTENT_SAFETY_ENDPOINT point to.
    assignments = re.findall(
        r"\{ principalId: (\w+), principalType: [^,]+, roleId: roles\.(\w+) \}", _module_text("tower/foundry.bicep")
    )
    assert sorted(assignments) == sorted(
        [
            ("riskPrincipalId", "cognitiveServicesOpenAIUser"),
            ("orchestratorPrincipalId", "cognitiveServicesOpenAIUser"),
            ("principalId", "cognitiveServicesOpenAIUser"),
            ("negotiationPrincipalId", "cognitiveServicesUser"),
            ("principalId", "azureAIUser"),
        ]
    )
    foundry = bicep_block(main, "module foundry '")
    assert "riskPrincipalId: ids['agent-risk'].principalId" in foundry
    assert "orchestratorPrincipalId: ids.orchestrator.principalId" in foundry
    assert "negotiationPrincipalId: ids['agent-negotiation'].principalId" in foundry
    key_vault = bicep_block(main, "module keyVault '")
    assert "negotiationPrincipalId: ids['agent-negotiation'].principalId" in key_vault
    assert "roles.keyVaultSecretsUser" in _module_text("tower/keyvault.bicep")

    orchestrator = bicep_block(main, "module orchestrator '")
    attached = bicep_block(orchestrator, "identities: ").strip("[]").split()
    env = bicep_env(orchestrator)
    agents = {
        "ORCHESTRATOR": "ids.orchestrator",
        "RISK": "ids['agent-risk']",
        "NEGOTIATION": "ids['agent-negotiation']",
        "SAFETY": "ids['agent-safety']",
        "SCHEDULE": "ids['agent-schedule']",
    }
    for agent, identity in agents.items():
        assert env[f"{agent}_CLIENT_ID"] == f"{identity}.clientId"
        assert identity in attached
    assert env["AZURE_CLIENT_ID"] == "ids.orchestrator.clientId"
    assert env["AZURE_OPENAI_ENDPOINT"] == "foundry.outputs.openAiEndpoint"
    assert env["CONTENT_SAFETY_ENDPOINT"] == "foundry.outputs.contentSafetyEndpoint"

    # shipyard_common.config picks each agent identity from exactly these variables.
    for agent in agents:
        monkeypatch.setenv(f"{agent}_CLIENT_ID", f"client-{agent.lower()}")
    assert Settings.from_env().agent_client_ids == {agent.lower(): f"client-{agent.lower()}" for agent in agents}


def test_service_configuration_is_the_specified_configuration() -> None:
    """Covers: DEP-01, SEC-02, SEC-09 (VAL-C01, VAL-C02)."""
    main = _main()
    function_common = bicep_env(bicep_block(_module_text("tower/function-app.bicep"), "properties: union("))
    blocks = {
        "ui": bicep_env(bicep_block(main, "module ui '")),
        "orchestrator": bicep_env(bicep_block(main, "module orchestrator '")),
        "solver": bicep_env(bicep_block(main, "module solver '")),
        "design-agent": bicep_env(bicep_block(_module_text("enclave/enclave.bicep"), "var designAgentEnv")),
        "partners": bicep_env(bicep_block(_module_text("partners/partners.bicep"), "var partnersEnv")),
        "yard-tools": function_common | bicep_env(bicep_block(main, "module yardTools '")),
        "commit-api": function_common | bicep_env(bicep_block(main, "module commitApi '")),
        "data-seed": bicep_env(bicep_block(main, "module dataSeed '")),
        "caj-seed-enclave": bicep_env(bicep_block(_module_text("enclave/enclave.bicep"), "var seedJobEnv")),
    }
    rows = table_rows(spec_section("## 7. Service configuration"))
    assert [backticked(row[0])[0] for row in rows] == list(blocks)

    for row in rows:
        service = backticked(row[0])[0]
        actual = blocks[service]
        specified = {}
        for token in backticked(row[1]):
            name, _, value = token.partition("=")
            if re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
                specified[name] = value
        assert set(actual) - {name for name in actual if name.startswith("AzureWebJobsStorage__")} == (
            COMMON_SETTINGS | set(specified)
        ), service
        for name, value in specified.items():
            if value and "<" not in value and actual[name].startswith("'"):
                assert actual[name] == f"'{value}'", f"{service}: {name}"


# Private networking (08 §3.10, SEC-10) and the seeding jobs (08 §3.11)
AZURE_CLOUD_SUFFIXES = {
    "${environment().suffixes.storage}": "core.windows.net",
    "${environment().suffixes.sqlServerHostname}": ".database.windows.net",
}
# Data services of 08 §3.10: module file and the symbol of its module in main.bicep (enclave.bicep for stenc).
DATA_SERVICES = {
    "st<token>": ("tower/function-storage.bicep", "functionStorage"),
    "cosmos-<token>": ("tower/cosmos.bicep", "cosmos"),
    "sql-<token>": ("tower/sql.bicep", "sql"),
    "kv-<token>": ("tower/keyvault.bicep", "keyVault"),
    "stenc<token>": ("enclave/storage.bicep", "storage"),
}
SUBNET = re.compile(
    r"\{ name: '(?P<name>[\w-]+)', addressPrefix: '(?P<prefix>[\d./]+)'(?:, delegation: '(?P<delegation>[\w./]+)')? \}"
)


def _zone_name(expression: str) -> str:
    name = expression.strip("'")
    for placeholder, value in AZURE_CLOUD_SUFFIXES.items():
        name = name.replace(placeholder, value)
    return name


def _group_ids(text: str) -> set[str]:
    groups = set(re.findall(r"groupId: '(\w+)'", text))
    for loop in re.findall(r"for groupId in \[([^\]]+)\]", text):
        groups.update(re.findall(r"'(\w+)'", loop))
    return groups


def _subnets(block: str) -> dict[str, tuple[ipaddress.IPv4Network, str | None]]:
    return {
        match["name"]: (ipaddress.IPv4Network(match["prefix"]), match["delegation"]) for match in SUBNET.finditer(block)
    }


def _spec_subnets(cell: str) -> dict[str, tuple[ipaddress.IPv4Network, str | None]]:
    tokens = backticked(cell)
    subnets: dict[str, tuple[ipaddress.IPv4Network, str | None]] = {}
    for index, token in enumerate(tokens):
        if token.startswith("snet-"):
            delegation = tokens[index + 2] if index + 2 < len(tokens) and "/" in tokens[index + 2] else None
            delegation = delegation if delegation and not delegation[0].isdigit() else None
            subnets[token] = (ipaddress.IPv4Network(tokens[index + 1]), delegation)
    return subnets


def _access_paths() -> dict[str, tuple[str, set[str], str | None]]:
    """08 §3.10 access paths: resource -> (publicNetworkAccess, private endpoint sub-resources, perimeter)."""
    paths: dict[str, tuple[str, set[str], str | None]] = {}
    for row in table_rows(spec_section("#### Access paths")):
        perimeter = backticked(row[3])
        paths[backticked(row[0])[0]] = (
            backticked(row[1])[0],
            set(backticked(row[2])),
            perimeter[0] if perimeter else None,
        )
    return paths


def test_data_services_have_no_open_public_access() -> None:
    """Covers: SEC-10, SEC-05, SEC-01 (VAL-S01, VAL-C02)."""
    everything = "\n".join(path.read_text(encoding="utf-8") for path in bicep_files())
    assert "firewallRules" not in everything, "no SQL firewall rule: the perimeter and the private endpoint decide"

    paths = _access_paths()
    assert set(paths) == set(DATA_SERVICES)
    for resource, (access, groups, perimeter) in paths.items():
        text = _module_text(DATA_SERVICES[resource][0])
        assert re.findall(r"publicNetworkAccess: '(\w+)'", text) == [access] and "'Enabled'" not in text, resource
        assert access == ("SecuredByPerimeter" if perimeter else "Disabled"), resource
        assert _group_ids(text) == groups, resource
        assert ("module privateEndpoint" in text) == bool(groups), resource
    storage = _module_text("tower/function-storage.bicep")
    assert "defaultAction: 'Deny'" in storage and "bypass: 'None'" in storage, "the host storage denies all but PEs"


def test_function_apps_reach_their_private_endpoints_through_the_tower_network() -> None:
    """Covers: SEC-10, SEC-09, NFR-04, DEP-01, DEP-04 (VAL-S01, VAL-C02)."""
    main = _main()
    network = bicep_block(main, "module towerNetwork '")
    (row,) = table_rows(spec_section("#### Virtual network"))
    assert backticked(row[0]) == ["vnet-tower-<token>"] and "name: 'vnet-tower-${resourceToken}'" in network
    space = ipaddress.IPv4Network(re.search(r"addressPrefix: '([\d./]+)'\n", network).group(1))
    subnets = _subnets(network)
    assert ipaddress.IPv4Network(backticked(row[1])[0]) == space
    assert _spec_subnets(row[2]) == subnets
    assert all(subnet.subnet_of(space) for subnet, _ in subnets.values())
    prefixes = [subnet for subnet, _ in subnets.values()]
    assert not any(a.overlaps(b) for i, a in enumerate(prefixes) for b in prefixes[i + 1 :])
    assert subnets["snet-private-endpoints"][1] is None, "private endpoints need an undelegated subnet"
    functions = subnets["snet-functions"]
    assert functions[1] == "Microsoft.App/environments" and functions[0].prefixlen <= 26, "two Flex apps share it"
    for module in ("yardTools", "commitApi"):
        assert "virtualNetworkSubnetId: subnetIds['snet-functions']" in bicep_block(main, f"module {module} '")
    # A subnet join holds the service association link lease: concurrent joins fail (Conflict).
    assert re.search(r"dependsOn: \[\s*yardTools\s*\]", bicep_block(main, "module commitApi '")), "one join at a time"
    assert "dependsOn" not in bicep_block(main, "module yardTools '")
    assert "virtualNetworkSubnetId: virtualNetworkSubnetId" in _module_text("tower/function-app.bicep")
    users = [path.name for path in bicep_files() if "/virtual-network.bicep'" in path.read_text(encoding="utf-8")]
    assert users == ["main.bicep"], "the tower network is the only network"

    zones = {backticked(row[0])[0]: backticked(row[1])[0] for row in table_rows(spec_section("#### Private DNS zones"))}
    zone_names = {
        key: _zone_name(value)
        for key, value in re.findall(
            r"^  (\w+): ('[^']+')$", bicep_block(main, "var privateDnsZoneNames"), re.MULTILINE
        )
    }
    assert set(zone_names.values()) == set(zones.values())
    for resource, (_, groups, _) in _access_paths().items():
        module, symbol = DATA_SERVICES[resource]
        if module.startswith("enclave/"):
            assert not groups, "the enclave has no network"
            continue
        block = bicep_block(main, f"module {symbol} '")
        assert ("subnetIds['snet-private-endpoints']" in block) == bool(groups), resource
        used = {zone_names[key] for key in zone_names if f"privateDnsZoneNames.{key}]" in block}
        assert used == {zones[group] for group in groups}, resource


def test_container_apps_reach_the_data_services_through_network_security_perimeters() -> None:
    """Covers: SEC-10, SEC-05, SEC-09 (VAL-S01, VAL-C02)."""
    everything = "\n".join(path.read_text(encoding="utf-8") for path in bicep_files())
    assert "vnetConfiguration" not in everything and "infrastructureSubnetId" not in everything, (
        "no Container Apps environment joins a network: it would create a public IP"
    )
    assert "internal: false" not in everything

    perimeter = _module_text("shared/network-perimeter.bicep")
    assert "name: 'data'" in perimeter and "name: 'subscription'" in perimeter
    assert "direction: 'Inbound'" in perimeter and "id: subscription().id" in perimeter
    assert "addressPrefixes" not in perimeter and "Outbound" not in perimeter
    assert re.findall(r"accessMode: '(\w+)'", perimeter) == ["Enforced"]

    blocks = {
        "nsp-tower-<token>": (bicep_block(_main(), "module towerPerimeter '"), "nsp-tower-${resourceToken}"),
        "nsp-enclave-<token>": (
            bicep_block(_module_text("enclave/enclave.bicep"), "module perimeter '"),
            "nsp-enclave-${resourceToken}",
        ),
    }
    symbols = {symbol: resource for resource, (_, symbol) in DATA_SERVICES.items()}
    members: dict[str, str] = {}
    rows = table_rows(spec_section("#### Network security perimeters"))
    assert {backticked(row[0])[0] for row in rows} == set(blocks)
    for row in rows:
        name = backticked(row[0])[0]
        block, bicep_name = blocks[name]
        assert f"name: '{bicep_name}'" in block, name
        tokens = backticked(row[2])
        specified = dict(zip(tokens[0::2], tokens[1::2], strict=True))
        declared = {
            symbols[symbol]: key
            for key, symbol in re.findall(r"^      (\w+): (\w+)\.outputs\.id$", block, re.MULTILINE)
        }
        assert declared == specified, name
        members.update(dict.fromkeys(declared, name))
    assert members == {resource: path[2] for resource, path in _access_paths().items() if path[2]}


def test_seeding_jobs_replace_the_deployer_on_private_data() -> None:
    """Covers: SEC-10, SEC-02, SEC-05, DATA-01 (VAL-S01, VAL-C02)."""
    main = _main()
    enclave = _module_text("enclave/enclave.bicep")
    tower_job = bicep_block(main, "module dataSeed '")
    assert "environmentId: towerEnv.outputs.id" in tower_job
    assert "identity: ids['seed-tower']" in tower_job
    assert "serviceName: 'data-seed'" in tower_job and "exists: dataSeedExists" in tower_job
    enclave_job = bicep_block(enclave, "module seedJob '")
    assert "environmentId: containerEnv.outputs.id" in enclave_job and "identity: seed" in enclave_job
    assert "serviceName" not in enclave_job, "azd deploys no image to the enclave job; the hook runs it"

    cosmos = _module_text("tower/cosmos.bicep")
    assert "{ principalId: seedPrincipalId, roleId: dataContributorRoleId, scope: databaseScope }" in cosmos
    assert "param principalId " not in cosmos, "the deployer has no Cosmos DB data role"
    assert "seedPrincipalId: ids['seed-tower'].principalId" in bicep_block(main, "module cosmos '")
    sql = _module_text("tower/sql.bicep")
    assert "sid: administrator.clientId" in sql and "principalType: 'Application'" in sql
    assert "azureADOnlyAuthentication: true" in sql
    assert "administrator: ids['seed-tower']" in bicep_block(main, "module sql '")
    storage = _module_text("enclave/storage.bicep")
    assert "param principalId " not in storage, "the deployer has no enclave storage role (SEC-05)"
    assert "principalId: seedPrincipalId" in storage and "seedPrincipalId: seed.principalId" in enclave
    assert "ids['seed-tower'].principalId" in bicep_block(main, "module registry '")
    assert "principalId: seed.principalId" in bicep_block(enclave, "module seedAcrPull '")
    job = _module_text("shared/container-job.bicep")
    assert "triggerType: 'Manual'" in job and "replicaRetryLimit: 0" in job
    assert "image: exists ? fetchImage.outputs.containers[0].image : placeholderJobImage" in job
