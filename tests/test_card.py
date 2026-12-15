"""Only client-facing information may cross the A2A to MCP discovery boundary."""

import pytest
from conftest import Agent, gateway
from mcp import Client

from a2a_mcp.card import AgentProfile
from a2a_mcp.cli import parse_args
from a2a_mcp.config import Settings

URL = "http://127.0.0.1:9011"


def test_guidance_uses_only_public_fields_and_keeps_examples():
    skill = {
        "name": "Reviewer",
        "description": "Code review",
        "examples": ["Review this diff.\nKeep formatting.", "Check the tests."],
        "tags": ["internal"],
        "securityRequirements": [{"private": []}],
    }
    card = {
        "name": "Reviewer",
        "description": "Code review",
        "url": "http://internal.invalid",
        "skills": [skill, skill, {"name": "Audit", "description": "Inspect dependencies."}],
    }
    profile = AgentProfile.from_card(card, Settings(URL, description="Review a change"))
    assert profile.markdown() == (
        "# Reviewer\n\nReview a change\n\n- Review this diff.\n  Keep formatting.\n- Check the tests."
        "\n\n## Audit\n\nInspect dependencies."
    )
    assert card["skills"][0]["tags"] == ["internal"]


def test_no_skills_and_long_description():
    description = "Review  code\n" + "x" * 400 + " details"
    profile = AgentProfile.from_card(
        {"name": "Reviewer", "description": description}, Settings(URL)
    )
    assert profile.summary == "Reviewer — " + " ".join(description.split())[:384]
    assert profile.markdown() == f"# Reviewer\n\n{description}"
    assert profile.instructions is None


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_remote_guide_is_opt_in_and_replaces_skill_details(tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    guide = tmp_path / "public.md"
    text = "# 代码审查\n\n- Specify a branch.  \n  Include a test plan.\n"
    guide.write_text(text, encoding="utf-8-sig")
    cfg = parse_args(
        ["--url", URL, "--description", "Review changes", "--instructions", "public.md"]
    )
    assert cfg.instructions == text and "代码审查" not in repr(cfg)
    async with (
        gateway(Agent(), description=cfg.description, instructions=cfg.instructions) as base,
        Client(base + "/mcp", mode=mode) as client,
    ):
        tools = await client.list_tools()
        index = str(tools) + client.instructions
        assert "Bridge Test — Review changes" in index
        assert "代码审查" not in index and "Answer test questions" not in index
        result = await client.call_tool("get_agent_card", {})
        assert not result.is_error
        assert result.content[0].text == text
        assert result.structured_content == {
            "name": "Bridge Test",
            "description": "Review changes",
            "instructions": text,
        }


@pytest.mark.parametrize("data", [None, b"", b" \n\t", b"\xff", b"binary\0data", "directory"])
def test_invalid_instructions_fail_at_startup(tmp_path, data, capsys):
    path = tmp_path / "guide.md"
    if data == "directory":
        path.mkdir()
    elif data is not None:
        path.write_bytes(data)
    with pytest.raises(SystemExit) as exc:
        parse_args(["--url", URL, "--instructions", str(path)])
    assert exc.value.code == 2
    assert "--instructions" in capsys.readouterr().err
