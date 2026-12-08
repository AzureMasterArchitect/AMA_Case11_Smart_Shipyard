"""The Copilot instructions, custom agents and skills under .github are well-formed and their links resolve.

Covers: CON-07, NFR-09 (VAL-S02).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.infra.support import REPO_ROOT, backticked, table_rows

GITHUB = REPO_ROOT / ".github"
SKILLS = sorted((GITHUB / "skills").glob("*/SKILL.md"))
AGENTS = sorted((GITHUB / "agents").glob("*.agent.md"))
INSTRUCTIONS = sorted((GITHUB / "instructions").glob("*.instructions.md"))
MARKDOWN = sorted(path for path in GITHUB.rglob("*.md") if not ({".venv", "node_modules"} & set(path.parts)))
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
TOOL_ALIASES = {"read", "edit", "search", "execute", "agent", "web", "todo"}
LINK = re.compile(r"\[[^\]\n]*\]\(([^)\s]+)\)")
FENCE = re.compile(r"^(```|~~~).*?^\1", re.MULTILINE | re.DOTALL)
CODE = re.compile(r"`[^`\n]*`")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def front_matter(path: Path) -> dict[str, str | list[str]]:
    """The single-line ``key: value`` fields of the YAML front matter (strings and flow lists)."""
    text = read(path)
    assert text.startswith("---\n"), f"{path.relative_to(REPO_ROOT)} has no front matter"
    fields: dict[str, str | list[str]] = {}
    for line in text[4 : text.index("\n---\n", 3)].split("\n"):
        key, separator, raw = line.partition(":")
        assert separator and key.strip(), f"{path.relative_to(REPO_ROOT)}: unexpected front matter line {line!r}"
        fields[key.strip()] = parse_value(raw.strip())
    return fields


def parse_value(raw: str) -> str | list[str]:
    if raw.startswith("[") and raw.endswith("]"):
        return [item.strip().strip("'\"") for item in raw[1:-1].split(",") if item.strip()]
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        return raw[1:-1]
    return raw


def ids(paths: list[Path]) -> list[str]:
    return [path.relative_to(GITHUB).as_posix() for path in paths]


def test_the_planned_assets_exist() -> None:
    assert (GITHUB / "copilot-instructions.md").is_file()
    assert SKILLS and AGENTS and INSTRUCTIONS


@pytest.mark.parametrize("path", SKILLS, ids=ids(SKILLS))
def test_skill_front_matter(path: Path) -> None:
    fields = front_matter(path)
    name = fields.get("name")
    assert name == path.parent.name, "the skill name must equal its folder name"
    assert isinstance(name, str) and SKILL_NAME.fullmatch(name) and len(name) <= 64
    description = fields.get("description")
    assert isinstance(description, str) and 0 < len(description) <= 1024
    assert "Use when" in description, "the description says when to use the skill"


@pytest.mark.parametrize("path", AGENTS, ids=ids(AGENTS))
def test_agent_front_matter(path: Path) -> None:
    fields = front_matter(path)
    description = fields.get("description")
    assert isinstance(description, str) and description.startswith("Use when")
    assert isinstance(fields.get("name"), str) and fields["name"]
    tools = fields.get("tools", [])
    assert isinstance(tools, list)
    unknown = [tool for tool in tools if tool not in TOOL_ALIASES and "/" not in tool]
    assert not unknown, f"unknown tool aliases: {unknown}"


@pytest.mark.parametrize("path", INSTRUCTIONS, ids=ids(INSTRUCTIONS))
def test_instructions_apply_to_existing_files(path: Path) -> None:
    apply_to = front_matter(path).get("applyTo")
    assert isinstance(apply_to, str) and apply_to
    for pattern in apply_to.split(","):
        assert next(REPO_ROOT.glob(pattern.strip()), None) is not None, f"{pattern} matches no file"


@pytest.mark.parametrize("path", MARKDOWN, ids=ids(MARKDOWN))
def test_relative_links_resolve(path: Path) -> None:
    prose = CODE.sub("", FENCE.sub("", read(path)))
    broken = []
    for target in LINK.findall(prose):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        if not (path.parent / target.split("#", 1)[0]).exists():
            broken.append(target)
    assert not broken, f"broken links: {broken}"


def asset_section() -> str:
    """The "Copilot assets" section of the specification README, up to the next heading."""
    text = read(REPO_ROOT / "Specification" / "README.md")
    start = text.index("## Copilot assets for incremental development")
    body = text.index("\n", start)
    end = re.search(r"^#{1,2} ", text[body:], re.MULTILINE)
    return text[start : body + end.start()] if end else text[start:]


def test_the_specification_lists_exactly_the_existing_agents_and_skills() -> None:
    section = asset_section()
    rows = {cells[0]: cells[2] for cells in table_rows(section)}
    named_agents = [token for token in backticked(rows["Custom agents"]) if SKILL_NAME.fullmatch(token)]
    named_skills = [token for token in backticked(rows["Skills"]) if SKILL_NAME.fullmatch(token)]
    assert named_agents and named_skills
    for agent in named_agents:
        assert (GITHUB / "agents" / f"{agent}.agent.md").is_file(), f"{agent} is named but has no agent file"
    for skill in named_skills:
        assert (GITHUB / "skills" / skill / "SKILL.md").is_file(), f"{skill} is named but has no skill"

    assets = [path.name.removesuffix(".agent.md") for path in AGENTS] + [path.parent.name for path in SKILLS]
    unlisted = [name for name in assets if not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", section)]
    assert not unlisted, f"list these assets in the Copilot assets table of Specification/README.md: {unlisted}"
