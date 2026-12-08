"""Helpers of the infrastructure tests: hook loading, fake credentials, fake Azure SDK transport, Bicep and APIM policy
parsing (offline)."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import re
import sys
import time
import urllib.parse
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
INFRA_DIR = REPO_ROOT / "infra"
HOOKS_DIR = INFRA_DIR / "hooks"
POLICY_DIR = INFRA_DIR / "modules" / "tower" / "policies"
APIM_BICEP = INFRA_DIR / "modules" / "tower" / "apim.bicep"
ALLOWLIST_JSON = REPO_ROOT / "src" / "shared" / "shipyard_common" / "data" / "wp_allowlist.json"
TOKEN = re.compile(r"__[A-Z][A-Z0-9_]*?__")


def load_module(name: str, path: Path) -> ModuleType:
    """Import a script by path; the hooks import ``hooklib`` by name, so it is registered in ``sys.modules``."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    # Do not leave __pycache__ folders next to the hooks and scripts (infra/hooks, scripts).
    write_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = write_bytecode
    return module


def load_hook(name: str) -> ModuleType:
    load_module("hooklib", HOOKS_DIR / "hooklib.py")
    return load_module("hooklib" if name == "hooklib" else f"infra_hook_{name}", HOOKS_DIR / f"{name}.py")


def make_jwt(claims: dict[str, Any]) -> str:
    """An unsigned JWT; the hooks only read its claims."""

    def encode(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    return f"{encode({'alg': 'none', 'typ': 'JWT'})}.{encode(claims)}.signature"


@dataclass(frozen=True)
class FakeToken:
    token: str
    expires_on: int


class FakeCredential:
    """``get_token`` like ``AzureDeveloperCliCredential`` (claim ``n`` = call number); records the scopes."""

    def __init__(self, claims: dict[str, Any] | None = None, lifetime: int = 3600) -> None:
        self.claims = claims or {"oid": str(uuid.uuid4()), "tid": str(uuid.uuid4())}
        self.lifetime = lifetime
        self.scopes: list[tuple[str, ...]] = []

    @property
    def calls(self) -> int:
        return len(self.scopes)

    def token_for_call(self, number: int) -> str:
        return make_jwt(dict(self.claims, n=number))

    def get_token(self, *scopes: str, **_: Any) -> FakeToken:
        self.scopes.append(scopes)
        return FakeToken(self.token_for_call(self.calls), int(time.time()) + self.lifetime)


@dataclass
class Sent:
    method: str
    path: str
    query: dict[str, str]
    headers: Any
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


def sdk_transport(handler: Callable[[Sent], tuple[int, Any]]) -> tuple[Any, list[Sent]]:
    """``RequestsTransport`` for Azure SDK clients; every request is recorded and answered by ``handler``."""
    requests = pytest.importorskip("requests")
    from azure.core.pipeline.transport import RequestsTransport
    from requests.adapters import HTTPAdapter
    from urllib3.response import HTTPResponse

    recorded: list[Sent] = []

    class FakeAdapter(HTTPAdapter):
        def send(
            self,
            request: Any,
            stream: bool = False,
            timeout: Any = None,
            verify: Any = True,
            cert: Any = None,
            proxies: Any = None,
        ) -> Any:
            body = request.body
            if hasattr(body, "read"):
                body = body.read()
            elif body is not None and not isinstance(body, bytes | str):
                body = b"".join(body)
            if isinstance(body, str):
                body = body.encode()
            url = urllib.parse.urlsplit(request.url)
            sent = Sent(
                request.method,
                urllib.parse.unquote(url.path),
                dict(urllib.parse.parse_qsl(url.query)),
                request.headers,
                body or b"",
            )
            recorded.append(sent)
            status, payload = handler(sent)
            content = b"" if payload is None else json.dumps(payload).encode()
            headers = {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(content))}
            raw = HTTPResponse(body=io.BytesIO(content), headers=headers, status=status, preload_content=False)
            return self.build_response(request, raw)

    session = requests.Session()
    session.mount("https://", FakeAdapter())
    return RequestsTransport(session=session, session_owner=False), recorded


def allowlist() -> dict[str, Any]:
    return json.loads(ALLOWLIST_JSON.read_text(encoding="utf-8"))


def bicep_policy_tokens() -> dict[str, str]:
    """``policyTokens`` of apim.bicep: token -> Bicep value expression."""
    text = APIM_BICEP.read_text(encoding="utf-8")
    block = re.search(r"var policyTokens = \{\n(?P<body>.*?)\n\}", text, re.DOTALL)
    assert block, "var policyTokens not found in apim.bicep"
    entries = re.findall(r"^\s*(__[A-Z0-9_]+__):\s*(.+?)\s*$", block.group("body"), re.MULTILINE)
    return dict(entries)


def evaluate_allowlist_token(expression: str, rules: dict[str, Any]) -> str | None:
    """Evaluate ``join(allowlist.<key>, ',')`` / ``string(allowlist.<key>)`` as Bicep does; None otherwise."""
    joined = re.fullmatch(r"join\(allowlist\.(\w+), ','\)", expression)
    if joined:
        return ",".join(rules[joined.group(1)])
    stringified = re.fullmatch(r"string\(allowlist\.(\w+)\)", expression)
    if stringified:
        return str(rules[stringified.group(1)])
    return None


def substitute(text: str, tokens: dict[str, str]) -> str:
    for token, value in tokens.items():
        text = text.replace(token, value)
    return text


def allowlist_token_values(backend: str = "api://partners", client_id: str = "client-id") -> dict[str, str]:
    """Token values as apim.bicep substitutes them (identity values are placeholders)."""
    rules = allowlist()
    values: dict[str, str] = {}
    for token, expression in bicep_policy_tokens().items():
        value = evaluate_allowlist_token(expression, rules)
        values[token] = value if value is not None else (backend if "RESOURCE" in token else client_id)
    return values


def _skip_literal(text: str, index: int) -> int:
    """Index after the C# string or char literal that starts at ``index``."""
    quote = text[index]
    index += 1
    while text[index] != quote:
        index += 2 if text[index] == "\\" else 1
    return index + 1


def policy_expressions(xml: str) -> list[tuple[int, int, str]]:
    """``(start, end, code)`` of every ``@(...)`` and ``@{...}`` policy expression (C# literals skipped)."""
    found: list[tuple[int, int, str]] = []
    index = 0
    while (start := xml.find("@", index)) != -1:
        if start + 1 >= len(xml) or xml[start + 1] not in "({" or xml[start - 1] not in '">':
            index = start + 1
            continue
        opener = xml[start + 1]
        closer = ")" if opener == "(" else "}"
        depth = 0
        position = start + 1
        while True:
            char = xml[position]
            if char in "\"'":
                position = _skip_literal(xml, position)
                continue
            if char == opener:
                depth += 1
            elif char == closer:
                depth -= 1
                if depth == 0:
                    break
            position += 1
        found.append((start, position + 1, xml[start + 2 : position]))
        index = position + 1
    return found


def neutralize_expressions(xml: str) -> str:
    """Replace policy expressions by ``@expr`` so the raw-XML policy parses as strict XML."""
    result, last = [], 0
    for start, end, _ in policy_expressions(xml):
        result.append(xml[last:start])
        result.append("@expr")
        last = end
    result.append(xml[last:])
    return "".join(result)


def allowlist_expression(xml: str) -> str:
    """Code of the ``set-variable allowlistViolations`` expression of partner-inbound.xml."""
    marker = xml.index('<set-variable name="allowlistViolations"')
    for start, _, code in policy_expressions(xml):
        if start > marker:
            return code
    raise AssertionError("allowlistViolations expression not found")


# ---------------------------------------------------------------------------------------------------------------------
# Specification/08 and Bicep source parsing (static checks that work without the Bicep CLI)
# ---------------------------------------------------------------------------------------------------------------------

SPEC_INFRA = REPO_ROOT / "Specification" / "08-infrastructure.md"
MAIN_BICEP = INFRA_DIR / "main.bicep"
PARAMETERS_JSON = INFRA_DIR / "main.parameters.json"
MODULES_DIR = INFRA_DIR / "modules"


def spec_section(heading: str) -> str:
    """Text of the 08 section that starts with ``heading`` up to the next heading of the same or a higher level."""
    lines = SPEC_INFRA.read_text(encoding="utf-8").splitlines()
    level = len(heading) - len(heading.lstrip("#"))
    start = next(index for index, line in enumerate(lines) if line.startswith(heading))
    fenced = False
    for end in range(start + 1, len(lines)):
        if lines[end].startswith("```"):
            fenced = not fenced
        elif not fenced and re.match(rf"#{{1,{level}}} ", lines[end]):
            return "\n".join(lines[start:end])
    return "\n".join(lines[start:])


def table_rows(section: str) -> list[list[str]]:
    """Cells of the Markdown table rows of a section (header and separator rows skipped; ``\\|`` is not a split)."""
    rows = [line for line in section.splitlines() if line.startswith("|")]
    return [
        [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", row)[1:-1]]
        for row in rows[2:]
        if not re.fullmatch(r"\|[-| :]+\|", row)
    ]


def code_block(section: str, language: str) -> str:
    match = re.search(rf"^```{language}\n(.*?)^```", section, re.DOTALL | re.MULTILINE)
    assert match, f"no {language} code block in the section"
    return match.group(1)


def backticked(cell: str) -> list[str]:
    return re.findall(r"`([^`]+)`", cell)


def bicep_block(text: str, header: str) -> str:
    """The balanced ``{...}`` or ``[...]`` that follows ``header`` (e.g. ``module orchestrator '``) in a Bicep file."""
    start = text.index(header)
    opener = re.compile(r"[\[{](?!\])").search(text, start)  # skips array type suffixes such as ``envVar[]``
    assert opener, f"no block after {header!r}"
    open_char = opener.group()
    close_char = "}" if open_char == "{" else "]"
    depth = 0
    for position in range(opener.start(), len(text)):
        depth += {open_char: 1, close_char: -1}.get(text[position], 0)
        if depth == 0:
            return text[opener.start() : position + 1]
    raise AssertionError(f"unbalanced block after {header!r}")


def bicep_env(block: str) -> dict[str, str]:
    """Container app ``{ name: 'X', value: <expr> }`` entries or function ``appSettings`` ``X: <expr>`` lines."""
    entries = dict(re.findall(r"\{ name: '([A-Z][A-Z0-9_]*)', value: (.+?) \}", block))
    entries.update(re.findall(r"^\s+([A-Z][A-Z0-9_]*): (.+?)\s*$", block, re.MULTILINE))
    return entries


def bicep_files() -> list[Path]:
    return sorted(INFRA_DIR.rglob("*.bicep"))
