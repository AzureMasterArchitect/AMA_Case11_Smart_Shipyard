"""The APIM partner policies against the Python allowlist (SEC-06, VAL-U03).

The static tests run everywhere. ``test_policy_expressions_match_python_allowlist`` compiles every policy expression
with the .NET SDK and Newtonsoft.Json and runs the same request bodies through the policy and through
``shipyard_common.allowlist.violations``; it needs ``dotnet`` and NuGet access, so it only runs with
``SHIPYARD_APIM_DOTNET=1``.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
from shipyard_common import allowlist as python_allowlist

from tests.infra import support

INBOUND = support.POLICY_DIR / "partner-inbound.xml"
AGENT_CARD = support.POLICY_DIR / "partner-agent-card.xml"
GATEWAY_BASE = "https://apim-test.azure-api.net/partners/welding/"
BACKEND = "api://shipyard-partners-test"
APIM_CLIENT_ID = "11111111-2222-3333-4444-555555555555"


def _tokens(text: str) -> set[str]:
    return set(support.TOKEN.findall(text))


def _substituted(path: Path) -> str:
    tokens = support.allowlist_token_values(BACKEND, APIM_CLIENT_ID)
    tokens["__GATEWAY_BASE__"] = GATEWAY_BASE
    return support.substitute(path.read_text(encoding="utf-8"), tokens)


def _policy_tree(path: Path) -> ET.Element:
    return ET.fromstring(support.neutralize_expressions(_substituted(path)))


def test_policy_tokens_mirror_allowlist_json() -> None:
    """Covers: SEC-06 (VAL-U03)."""
    rules = support.allowlist()
    expressions = support.bicep_policy_tokens()
    used_keys = set()
    for token, expression in expressions.items():
        value = support.evaluate_allowlist_token(expression, rules)
        if value is None:
            continue
        key = re.search(r"allowlist\.(\w+)", expression).group(1)
        used_keys.add(key)
        expected = str(rules[key]) if isinstance(rules[key], int) else ",".join(rules[key])
        assert value == expected, token
    assert used_keys == set(rules) - {"description"}, "every rule of wp_allowlist.json must reach the policy"
    names = [name for key in used_keys if isinstance(rules[key], list) for name in rules[key]]
    assert all(re.fullmatch(r"[A-Za-z0-9_./-]+", name) for name in names), "names must be safe in a C# literal"
    apim = support.APIM_BICEP.read_text(encoding="utf-8")
    assert "loadJsonContent('../../../src/shared/shipyard_common/data/wp_allowlist.json')" in apim
    assert python_allowlist.ALLOWLIST_PATH.resolve() == support.ALLOWLIST_JSON.resolve()


def test_policy_templates_use_only_substituted_tokens() -> None:
    """Covers: SEC-06 (VAL-U03)."""
    bicep_tokens = set(support.bicep_policy_tokens())
    inbound = INBOUND.read_text(encoding="utf-8")
    card = AGENT_CARD.read_text(encoding="utf-8")
    assert _tokens(inbound) == bicep_tokens
    assert _tokens(card) == {"__BACKEND_RESOURCE__", "__APIM_CLIENT_ID__", "__GATEWAY_BASE__"}
    assert "replace(agentCardPolicy, '__GATEWAY_BASE__'" in support.APIM_BICEP.read_text(encoding="utf-8")
    for path in (INBOUND, AGENT_CARD):
        assert not _tokens(_substituted(path)), path.name


def test_inbound_policy_order_and_boundary_controls() -> None:
    """Covers: SEC-06, SEC-01 (VAL-U03)."""
    inbound = _policy_tree(INBOUND).find("inbound")
    assert inbound is not None
    names = [child.tag for child in inbound]
    assert names[:3] == ["base", "set-variable", "choose"], "the allowlist runs before anything else"
    assert names.index("authentication-managed-identity") > names.index("choose")
    rate_limit = inbound.find("rate-limit")
    assert rate_limit is not None and rate_limit.attrib == {"calls": "30", "renewal-period": "60"}
    auth = inbound.find("authentication-managed-identity")
    assert auth is not None and auth.attrib == {"resource": BACKEND, "client-id": APIM_CLIENT_ID}
    header = inbound.find("set-header[@name='Ocp-Apim-Subscription-Key']")
    assert header is not None and header.attrib["exists-action"] == "delete"
    query = inbound.find("set-query-parameter[@name='subscription-key']")
    assert query is not None and query.attrib["exists-action"] == "delete"
    rejection = inbound.find("choose/when/return-response")
    assert rejection is not None
    assert rejection.find("set-status").attrib["code"] == "400"
    outbound = _policy_tree(INBOUND).find("outbound/choose/when/return-response")
    assert outbound is not None and outbound.find("set-status").attrib["code"] == "502"
    assert json.loads(outbound.find("set-body").text) == {
        "error": "UPSTREAM_ERROR",
        "message": "partner response too large",
    }
    expressions = support.policy_expressions(_substituted(INBOUND))
    assert "> 65536" in expressions[-1][2]
    assert f"raw.Length > {support.allowlist()['maxBodyBytes']}" in support.allowlist_expression(_substituted(INBOUND))


def test_agent_card_policy_rewrites_interfaces_to_the_gateway() -> None:
    """Covers: SEC-06 (VAL-U03)."""
    tree = _policy_tree(AGENT_CARD)
    inbound = tree.find("inbound")
    auth = inbound.find("authentication-managed-identity")
    assert auth is not None and auth.attrib == {"resource": BACKEND, "client-id": APIM_CLIENT_ID}
    assert inbound.find("set-header[@name='Ocp-Apim-Subscription-Key']").attrib["exists-action"] == "delete"
    codes = [code for _, _, code in support.policy_expressions(_substituted(AGENT_CARD))]
    assert len(codes) == 2
    assert 'item["url"] = "' + GATEWAY_BASE + '"' in codes[1]


@pytest.mark.parametrize("path", [INBOUND, AGENT_CARD], ids=lambda p: p.name)
def test_policy_expressions_are_unambiguous_in_rawxml(path: Path) -> None:
    """Covers: SEC-06, DEP-02 (VAL-U03)."""
    text = _substituted(path)
    for _, _, code in support.policy_expressions(text):
        assert "&" not in code, "XML entities in rawxml expressions are ambiguous"
        assert not re.search(r"'(\\'|\"|\{|\})'", code), "no quote or brace character literals"
        assert "//" not in code.replace("https://", ""), "no line comments (XML may normalise newlines)"


# ---------------------------------------------------------------------------------------------------------------------
# VAL-U03 with the .NET SDK: the policy expressions compiled against Newtonsoft.Json
# ---------------------------------------------------------------------------------------------------------------------

VALID_BODY: dict[str, Any] = {
    "jsonrpc": "2.0",
    "id": "req-1",
    "method": "SendMessage",
    "params": {
        "message": {
            "messageId": "msg-1",
            "contextId": "ctx-1",
            "role": "ROLE_USER",
            "parts": [
                {
                    "data": {
                        "wpId": "WP-H2-WELD-07",
                        "scopeSummary": "Additional fillet welds on block B12",
                        "window": {"start": "2026-05-04", "finish": "2026-05-15"},
                        "quantities": {"weldLengthM": 42.5, "areaM2": 0, "pipeSpools": 3},
                        "zone": "Z-DRY-1",
                        "prerequisites": ["WP-H2-BLK-12"],
                        "status": "requested",
                    },
                    "mediaType": "application/json",
                }
            ],
        },
        "configuration": {"acceptedOutputModes": ["application/json"]},
    },
}


def _with(path: str, value: Any, body: dict[str, Any] | None = None) -> bytes:
    """A copy of the valid body with ``value`` at the dotted ``path`` (``parts.0`` indexes lists)."""
    document = json.loads(json.dumps(body or VALID_BODY))
    target: Any = document
    keys = path.split(".")
    for key in keys[:-1]:
        target = target[int(key)] if isinstance(target, list) else target[key]
    last = keys[-1]
    if isinstance(target, list):
        target[int(last)] = value
    elif value is _DELETE:
        del target[last]
    else:
        target[last] = value
    return json.dumps(document).encode()


_DELETE = object()
PART = "params.message.parts.0"


def _raw(text: str) -> bytes:
    return text.encode("utf-8")


def _cases() -> list[tuple[str, bytes | None, bool]]:
    """``(id, raw body, method text may differ)``; the flag marks list/dict methods (Python repr vs. JSON)."""
    valid = json.dumps(VALID_BODY).encode()
    padded = dict(VALID_BODY, id="")
    filler = python_allowlist.allowlist()["maxBodyBytes"] - len(json.dumps(padded).encode())
    max_size = json.dumps(dict(padded, id="x" * filler)).encode()
    assert len(max_size) == python_allowlist.allowlist()["maxBodyBytes"]
    cases: list[tuple[str, bytes | None, bool]] = [
        ("valid", valid, False),
        ("valid-pretty", json.dumps(VALID_BODY, indent=2).encode(), False),
        (
            "get-task",
            _raw('{"jsonrpc":"2.0","id":7,"method":"GetTask","params":{"id":"t-1","historyLength":2}}'),
            False,
        ),
        ("extra-top-level-key", _with("extra", "x"), False),
        ("top-level-keys-sorted-before-method", _raw('{"zeta":1,"method":"Delete","alpha":2,"jsonrpc":"2.0"}'), False),
        ("no-body", None, False),
        ("empty-body", b"", False),
        ("whitespace-body", b" \n", False),
        ("json-array", b"[]", False),
        ("json-string", b'"SendMessage"', False),
        ("json-null", b"null", False),
        ("json-true", b"true", False),
        ("json-number", b"12", False),
        ("truncated", valid[:-1], False),
        ("trailing-garbage", valid + b"x", False),
        ("two-roots", valid + b" {}", False),
        ("block-comment", valid[:-1] + b' /* "unitCost": 1 */}', False),
        ("line-comment", valid[:-1] + b'\n// "unitCost": 1\n}', False),
        ("trailing-comment", valid + b" /* hidden */", False),
        ("single-quotes", _raw("{'method':'SendMessage'}"), False),
        (
            "unquoted-key",
            _raw('{"method":"SendMessage","params":{"message":{"parts":[{"data":{status:"x"}}]}}}'),
            False,
        ),
        ("trailing-comma-object", valid[:-1] + b",}", False),
        ("trailing-comma-array", _raw('{"method":"SendMessage","params":{"id":[1,2,]}}'), False),
        ("double-comma", _raw('{"method":"SendMessage","params":{"id":[1,,2]}}'), False),
        ("missing-value", _raw('{"method":"SendMessage","params":{"id":}}'), False),
        ("hex-number", _raw('{"method":"SendMessage","params":{"id":0x1F}}'), False),
        ("undefined", _raw('{"method":"SendMessage","params":{"id":undefined}}'), False),
        ("constructor", _raw('{"method":"SendMessage","params":{"id":new Date(1)}}'), False),
        ("bom", b"\xef\xbb\xbf" + valid, False),
        ("invalid-utf8-in-value", valid.replace(b"Additional", b"Addition\xff"), False),
        ("truncated-utf8-sequence", valid.replace(b"Additional", b"Additio\xf0\x9f\x98"), False),
        ("raw-control-character", valid.replace(b"Additional", b"Addi\ttional"), False),
        ("escaped-control-character", valid.replace(b"Additional", b"Addi\\ttional"), False),
        ("non-ascii-value", _with(f"{PART}.data.scopeSummary", "Schwei\u00dfnaht \u6eb6\u63a5 \U0001f6a2"), False),
        ("nan-and-infinity", _raw('{"method":"SendMessage","params":{"historyLength":NaN,"id":-Infinity}}'), False),
        ("duplicate-method-last-wins", _raw('{"method":"Delete","method":"SendMessage"}'), False),
        ("duplicate-method-bad-last", _raw('{"method":"SendMessage","method":"Delete"}'), False),
        ("too-large", valid[:-1] + b',"pad":"' + b"x" * 16384 + b'"}', False),
        ("max-size", max_size, False),
        ("max-size-plus-one", json.dumps(dict(padded, id="x" * (filler + 1))).encode(), False),
        ("method-missing", _with("method", _DELETE), False),
        ("method-null", _with("method", None), False),
        ("method-unknown", _with("method", "tasks/cancel"), False),
        ("method-case", _with("method", "sendmessage"), False),
        ("method-empty", _with("method", ""), False),
        ("method-true", _with("method", True), False),
        ("method-false", _with("method", False), False),
        ("method-int", _with("method", 1), False),
        ("method-negative-zero-int", _raw('{"method":-0}'), False),
        ("method-big-int", _raw('{"method":123456789012345678901234567890}'), False),
        ("method-float", _with("method", 1.5), False),
        ("method-float-integral", _raw('{"method":1.0}'), False),
        ("method-negative-zero", _raw('{"method":-0.0}'), False),
        ("method-exponent", _raw('{"method":1e5}'), False),
        ("method-small", _raw('{"method":1e-05}'), False),
        ("method-large", _raw('{"method":1e+16}'), False),
        ("method-1e15", _raw('{"method":1E15}'), False),
        ("method-1e22", _with("method", 1e22), False),
        ("method-mantissa-e16", _with("method", 1.2345e16), False),
        ("method-mantissa-e15", _with("method", 1.2345e15), False),
        ("method-subnormal", _with("method", 5e-324), False),
        ("method-max-float", _with("method", 1.7976931348623157e308), False),
        ("method-fraction", _with("method", 0.00012), False),
        ("method-fraction-exponent", _raw('{"method":0.5e1}'), False),
        ("method-sum", _with("method", 0.1 + 0.2), False),
        ("method-third", _with("method", 1 / 3), False),
        ("method-negative", _with("method", -1.5), False),
        ("method-trailing-zeros", _raw('{"method":120.000}'), False),
        ("method-nan", _raw('{"method":NaN}'), False),
        ("method-infinity", _raw('{"method":-Infinity}'), False),
        ("method-date-like", _with("method", "2026-05-04T08:00:00Z"), False),
        ("method-list", _with("method", ["SendMessage"]), True),
        ("method-object", _with("method", {"name": "SendMessage"}), True),
        ("params-extra-sorted", _with("params.zeta", 1, json.loads(_with("params.alpha", 1))), False),
        ("params-list", _with("params", [1]), False),
        ("params-string", _with("params", "x"), False),
        ("params-true", _with("params", True), False),
        ("params-number", _with("params", 3), False),
        ("params-nan", _raw('{"method":"SendMessage","params":NaN}'), False),
        ("params-date-like", _with("params", "2026-05-04T08:00:00Z"), False),
    ]
    for falsy_name, falsy in (
        ("null", "null"),
        ("false", "false"),
        ("zero", "0"),
        ("negative-zero", "-0"),
        ("zero-float", "0.0"),
        ("empty-string", '""'),
        ("empty-list", "[]"),
        ("empty-object", "{}"),
    ):
        cases.append((f"params-falsy-{falsy_name}", _raw('{"method":"SendMessage","params":' + falsy + "}"), False))
        cases.append(
            (
                f"parts-falsy-{falsy_name}",
                _raw('{"method":"Bad","params":{"message":{"role":"x","parts":' + falsy + "}}}"),
                False,
            )
        )
    cases += [
        ("message-missing", _with("params.message", _DELETE), False),
        ("message-null", _with("params.message", None), False),
        ("message-string", _with("params.message", "hello"), False),
        ("message-false", _with("params.message", False), False),
        ("message-list", _with("params.message", [{"parts": []}]), False),
        (
            "message-extra-keys",
            _with("params.message.metadata", {}, json.loads(_with("params.message.extensions", []))),
            False,
        ),
        ("parts-string", _with("params.message.parts", "ab"), False),
        ("parts-string-astral", _with("params.message.parts", "a\U0001f6a2b"), False),
        (
            "parts-string-escaped-pair",
            _raw('{"method":"SendMessage","params":{"message":{"parts":"\\ud83d\\ude22"}}}'),
            False,
        ),
        (
            "parts-string-lone-surrogate",
            _raw('{"method":"SendMessage","params":{"message":{"parts":"x\\ud83d"}}}'),
            False,
        ),
        ("parts-string-date-like", _with("params.message.parts", "2026-05-04T08:00:00Z"), False),
        ("parts-object", _with("params.message.parts", {"a": 1, "b": {"data": {}}}), False),
        ("parts-number", _with("params.message.parts", 5), False),
        ("parts-true", _with("params.message.parts", True), False),
        ("parts-float", _with("params.message.parts", 0.5), False),
        ("part-text", _with(PART, {"text": "free text"}), False),
        ("part-string", _with(PART, "data"), False),
        ("part-null", _with(PART, None), False),
        ("part-list", _with(PART, [{"data": {}}]), False),
        ("part-extra-keys", _with(f"{PART}.metadata", {"x": 1}, json.loads(_with(f"{PART}.filename", "a.txt"))), False),
        ("part-data-null", _with(f"{PART}.data", None), False),
        ("part-data-string", _with(f"{PART}.data", "WP-1"), False),
        ("part-data-list", _with(f"{PART}.data", [{"wpId": "WP-1"}]), False),
        (
            "data-extra-sorted",
            _with(f"{PART}.data.unitCost", 9, json.loads(_with(f"{PART}.data.contractValue", 1))),
            False,
        ),
        ("window-extra", _with(f"{PART}.data.window.slackDays", 2), False),
        ("window-string", _with(f"{PART}.data.window", "2026-05"), False),
        ("window-null", _with(f"{PART}.data.window", None), False),
        ("quantities-extra", _with(f"{PART}.data.quantities.steelTonnes", 4), False),
        ("quantities-list", _with(f"{PART}.data.quantities", [1, 2]), False),
        ("quantities-empty", _with(f"{PART}.data.quantities", {}), False),
        ("nested-keys-not-checked", _with(f"{PART}.data.prerequisites", [{"secret": 1}]), False),
        (
            "mixed-parts",
            _with(
                "params.message.parts",
                [
                    {"text": "hi"},
                    {"data": {"wpId": "WP-1", "costEur": 5, "window": {"start": "x", "buffer": 1}}, "kind": "data"},
                    {"data": 3},
                    {"data": {"quantities": {"areaM2": 1, "hours": 2}}},
                ],
            ),
            False,
        ),
        (
            "everything-wrong",
            _raw('{"method":"X","params":{"z":1,"message":{"y":2,"parts":[{"data":{"x":3}}]}}}'),
            False,
        ),
        ("non-ascii-key", _with(f"{PART}.data.\u00e9t\u00e9", 1), False),
        ("astral-key", _with(f"{PART}.data.\U0001f6a2", 1, json.loads(_with(f"{PART}.data.a", 1))), False),
    ]
    return cases


def python_violations(raw: bytes | None) -> list[str] | None:
    """The reference: ``violations(json.loads(body), len(body))``; None when Python cannot evaluate the body."""
    data = raw or b""
    try:
        body = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        body = None
    try:
        return python_allowlist.violations(body, len(data))
    except TypeError:
        return None


def test_python_allowlist_reference_cases() -> None:
    """Covers: SEC-06 (VAL-U03)."""
    cases = {case_id: raw for case_id, raw, _ in _cases()}
    assert python_violations(cases["valid"]) == []
    assert python_violations(cases["get-task"]) == []
    assert python_violations(cases["max-size"]) == []
    assert python_violations(cases["max-size-plus-one"]) == ["$ (body too large)"]
    assert python_violations(cases["extra-top-level-key"]) == ["$.extra"]
    assert python_violations(cases["top-level-keys-sorted-before-method"]) == [
        "$.alpha",
        "$.zeta",
        "$.method (Delete)",
    ]


_FAKE_APIM = """
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

public sealed class FakeBody
{
    private readonly byte[] raw;
    public FakeBody(byte[] raw) { this.raw = raw; }
    public T As<T>(bool preserveContent = false)
    {
        object value;
        if (typeof(T) == typeof(byte[])) value = raw;
        else if (typeof(T) == typeof(string)) value = Encoding.UTF8.GetString(raw);
        else if (typeof(T) == typeof(JObject)) value = JObject.Parse(Encoding.UTF8.GetString(raw));
        else if (typeof(T) == typeof(JToken)) value = JToken.Parse(Encoding.UTF8.GetString(raw));
        else throw new NotSupportedException(typeof(T).FullName);
        return (T)value;
    }
}

public sealed class FakeMessage
{
    public FakeBody Body { get; set; }
    public int StatusCode { get; set; }
}

public sealed class FakeContext
{
    public FakeMessage Request { get; } = new FakeMessage();
    public FakeMessage Response { get; } = new FakeMessage();
    public Dictionary<string, object> Variables { get; } = new Dictionary<string, object>();
}

public static class Policy
{
__METHODS__
}

public static class Program
{
    private static FakeBody Body(JObject item)
    {
        JToken raw = item["raw"];
        return raw == null || raw.Type == JTokenType.Null ? null : new FakeBody(Convert.FromBase64String((string)raw));
    }

    public static int Main(string[] args)
    {
        JArray results = new JArray();
        foreach (JObject item in JArray.Parse(File.ReadAllText(args[0])))
        {
            FakeContext context = new FakeContext();
            JObject result = new JObject(new JProperty("id", item["id"]));
            string kind = (string)item["kind"];
            if (kind == "inbound")
            {
                context.Request.Body = Body(item);
                string violations = (string)Policy.Violations(context);
                context.Variables["allowlistViolations"] = violations;
                bool rejects = (bool)Policy.Rejects(context);
                result["violations"] = violations;
                result["rejects"] = rejects;
                result["response"] = rejects ? (string)Policy.RejectBody(context) : null;
            }
            else if (kind == "outbound")
            {
                context.Response.Body = Body(item);
                result["tooLarge"] = (bool)Policy.ResponseTooLarge(context);
            }
            else
            {
                context.Response.StatusCode = (int)item["status"];
                context.Response.Body = Body(item);
                bool rewrite = (bool)Policy.CardCondition(context);
                result["rewrite"] = rewrite;
                result["card"] = rewrite ? (string)Policy.CardBody(context) : null;
            }
            results.Add(result);
        }
        File.WriteAllText(args[1], results.ToString());
        return 0;
    }
}
"""

_PROJECT = """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>__TFM__</TargetFramework>
    <Nullable>disable</Nullable>
    <ImplicitUsings>disable</ImplicitUsings>
    <LangVersion>7.3</LangVersion>
  </PropertyGroup>
  <ItemGroup>
    <PackageReference Include="Newtonsoft.Json" Version="13.0.3" />
  </ItemGroup>
</Project>
"""


def _harness_methods() -> str:
    inbound = support.policy_expressions(_substituted(INBOUND))
    card = support.policy_expressions(_substituted(AGENT_CARD))
    inbound_text = _substituted(INBOUND)
    card_text = _substituted(AGENT_CARD)
    kinds = [inbound_text[start + 1] for start, _, _ in inbound] + [card_text[start + 1] for start, _, _ in card]
    assert kinds == ["{", "(", "{", "(", "(", "{"], "policy expressions changed; update the VAL-U03 harness"
    names = ["Violations", "Rejects", "RejectBody", "ResponseTooLarge", "CardCondition", "CardBody"]
    methods = []
    for name, kind, (_, _, code) in zip(names, kinds, inbound + card, strict=True):
        body = code if kind == "{" else f"return ({code});"
        methods.append(f"    public static object {name}(FakeContext context)\n    {{\n{body}\n    }}\n")
    return "\n".join(methods)


def _dotnet_framework(dotnet: str, env: dict[str, str]) -> str:
    version = subprocess.run([dotnet, "--version"], capture_output=True, text=True, env=env, check=True).stdout
    return f"net{version.strip().split('.')[0]}.0"


@pytest.mark.skipif(
    os.environ.get("SHIPYARD_APIM_DOTNET") != "1" or shutil.which("dotnet") is None,
    reason="set SHIPYARD_APIM_DOTNET=1 with the .NET SDK installed (downloads Newtonsoft.Json from NuGet)",
)
def test_policy_expressions_match_python_allowlist(tmp_path: Path) -> None:
    """Covers: SEC-06 (VAL-U03)."""
    dotnet = shutil.which("dotnet")
    assert dotnet is not None
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    env = dict(
        os.environ,
        TMPDIR=str(scratch),
        DOTNET_CLI_TELEMETRY_OPTOUT="1",
        DOTNET_NOLOGO="1",
        DOTNET_SKIP_FIRST_TIME_EXPERIENCE="1",
    )
    project = tmp_path / "apim-harness"
    project.mkdir()
    (project / "Harness.csproj").write_text(_PROJECT.replace("__TFM__", _dotnet_framework(dotnet, env)))
    (project / "Program.cs").write_text(_FAKE_APIM.replace("__METHODS__", _harness_methods()))

    cases = _cases()
    requests: list[dict[str, Any]] = [
        {"id": case_id, "kind": "inbound", "raw": None if raw is None else base64.b64encode(raw).decode()}
        for case_id, raw, _ in cases
    ]
    card = {
        "protocolVersion": "1.0",
        "name": "Welding partner",
        "supportedInterfaces": [
            {"url": "https://ca-partners.internal/welding/", "protocolBinding": "JSONRPC"},
            "not-an-object",
        ],
    }
    card_raw = base64.b64encode(json.dumps(card).encode()).decode()
    requests += [
        {"id": "card-200", "kind": "card", "status": 200, "raw": card_raw},
        {"id": "card-404", "kind": "card", "status": 404, "raw": card_raw},
        {"id": "card-no-interfaces", "kind": "card", "status": 200, "raw": base64.b64encode(b'{"name":"x"}').decode()},
        {"id": "response-max", "kind": "outbound", "raw": base64.b64encode(b"x" * 65536).decode()},
        {"id": "response-too-large", "kind": "outbound", "raw": base64.b64encode(b"x" * 65537).decode()},
        {"id": "response-empty", "kind": "outbound", "raw": None},
    ]
    cases_file = tmp_path / "cases.json"
    cases_file.write_text(json.dumps(requests))
    output = tmp_path / "results.json"
    completed = subprocess.run(
        [dotnet, "run", "--project", str(project), "--", str(cases_file), str(output)],
        capture_output=True,
        text=True,
        env=env,
        timeout=900,
    )
    assert completed.returncode == 0, completed.stdout[-4000:] + completed.stderr[-4000:]
    results = {item["id"]: item for item in json.loads(output.read_text(encoding="utf-8"))}

    mismatches = []
    for case_id, raw, method_may_differ in cases:
        result = results[case_id]
        actual = json.loads(result["violations"])
        if result["rejects"] is not bool(actual):
            mismatches.append(f"{case_id}: rejects={result['rejects']} for violations {actual}")
        if actual and json.loads(result["response"]) != {
            "error": "ALLOWLIST_VIOLATION",
            "message": actual[0],
            "details": actual,
        }:
            mismatches.append(f"{case_id}: unexpected 400 body {result['response']}")
        expected = python_violations(raw)
        if expected is None:
            if not actual:
                mismatches.append(f"{case_id}: Python raises TypeError, so the policy must reject; got []")
            continue
        if method_may_differ:
            actual = [re.sub(r"^\$\.method \(.*\)$", "$.method (...)", v) for v in actual]
            expected = [re.sub(r"^\$\.method \(.*\)$", "$.method (...)", v) for v in expected]
        if actual != expected:
            mismatches.append(f"{case_id}: policy {actual} != python {expected}")
    assert not mismatches, "\n".join(mismatches)

    rewritten = json.loads(results["card-200"]["card"])
    assert rewritten["supportedInterfaces"][0] == {"url": GATEWAY_BASE, "protocolBinding": "JSONRPC"}
    assert rewritten["supportedInterfaces"][1] == "not-an-object"
    assert rewritten["name"] == card["name"]
    assert results["card-404"]["rewrite"] is False
    assert json.loads(results["card-no-interfaces"]["card"]) == {"name": "x"}
    assert results["response-max"]["tooLarge"] is False
    assert results["response-too-large"]["tooLarge"] is True
    assert results["response-empty"]["tooLarge"] is False
