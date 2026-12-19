"""Checks for the Claude Code plugin's skills and manifest."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
SKILLS = ("summarize-fiction", "outline-nonfiction", "map-reference", "transcribe-figures")
TOOL_LIKE = re.compile(r"^(get|save|set|list|delete|search)_[a-z_]+$")
COMMON_TOOLS = ("get_summaries", "save_section_summary", "save_book_overview", "get_book_chunks")
FIGURE_TOOLS = ("list_figures", "get_figure", "save_figure_transcription")


def _skill_text(name: str) -> str:
    return (PLUGIN / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def _frontmatter(text: str) -> dict[str, str]:
    match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    assert match, "SKILL.md must open with a --- frontmatter block"
    # Single-line `key: value` fields only; PyYAML isn't a declared dependency.
    fields = re.findall(r"^(name|description):[ \t]*(.+)$", match.group(1), re.MULTILINE)
    return {key: value.strip() for key, value in fields}


@pytest.mark.parametrize("name", SKILLS)
def test_each_skill_has_frontmatter(name: str) -> None:
    meta = _frontmatter(_skill_text(name))
    assert meta["name"] == name
    assert meta["description"].startswith("Use when")


@pytest.mark.parametrize("name", SKILLS)
async def test_skills_reference_only_real_tools(name: str) -> None:
    from mnemo.mcp.server import mcp

    tools = {t.name for t in await mcp.list_tools()}
    # A call like `get_summaries(book_id, ...)` counts as a mention of its tool.
    # Drop fenced blocks first, or their backticks shift the inline-span pairing.
    prose = re.sub(r"```.*?```", "", _skill_text(name), flags=re.DOTALL)
    spans = re.findall(r"`([^`]+)`", prose)
    mentioned = {re.split(r"\(", span, maxsplit=1)[0].strip() for span in spans}
    tool_like = {m for m in mentioned if TOOL_LIKE.match(m)}
    assert tool_like - tools == set()
    if name == "transcribe-figures":
        assert set(FIGURE_TOOLS) <= mentioned
        return
    for tool in COMMON_TOOLS:
        assert tool in mentioned, tool
    if name == "map-reference":
        assert "set_reading_position" not in mentioned
    else:
        assert "set_reading_position" in mentioned


def test_plugin_version_matches_pyproject() -> None:
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert manifest["name"] == "mnemo"
    assert manifest["version"] == pyproject["project"]["version"]


def test_marketplace_lists_plugin() -> None:
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    assert market["name"] == "mnemo"
    assert {"name": "mnemo", "source": "./plugin"}.items() <= market["plugins"][0].items()
