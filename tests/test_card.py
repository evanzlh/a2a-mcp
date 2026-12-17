"""The MCP index discloses only the configured public summary."""

import sys

import pytest
from conftest import gateway
from mcp import Client

from a2a_mcp.card import AgentProfile
from a2a_mcp.cli import parse_args


def test_no_skills_and_long_description():
    description = "Review  code\n" + "x" * 400 + " details"
    profile = AgentProfile.from_settings(
        parse_args(["--acp", sys.executable, "--name", "Reviewer", "--description", description])
    )
    assert profile.summary == "Reviewer — " + " ".join(description.split())[:384]
    assert profile.markdown() == f"# Reviewer\n\n{description}\n\n{profile.limits.guidance}"
    assert profile.instructions is None


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_guide_is_opt_in(tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    guide = tmp_path / "public.md"
    text = "# 代码审查\n\n- Specify a branch.  \n  Include a test plan.\n"
    guide.write_text(text, encoding="utf-8-sig")
    cfg = parse_args(
        ["--acp", sys.executable, "--description", "Review changes", "--instructions", "public.md"]
    )
    assert cfg.instructions == text and "代码审查" not in repr(cfg)
    async with (
        gateway(
            description=cfg.description,
            instructions=cfg.instructions,
            task_timeout=90,
            max_task_timeout=240,
        ) as base,
        Client(base + "/mcp", mode=mode) as client,
    ):
        tools = await client.list_tools()
        index = str(tools) + client.instructions
        assert "Bridge Test — Review changes" in index
        assert "代码审查" not in index and "Answer test questions" not in index
        result = await client.call_tool("get_agent_card", {})
        assert not result.is_error
        guide = result.content[0].text
        assert guide.startswith(text)
        assert "90 seconds" in guide and "240 seconds" in guide and "timeout_seconds" in guide
        assert result.structured_content == {
            "name": "Bridge Test",
            "description": "Review changes",
            "instructions": text,
            "limits": {"default_task_timeout_seconds": 90, "max_task_timeout_seconds": 240},
        }


@pytest.mark.parametrize("option", ["--instructions", "--system-prompt"])
@pytest.mark.parametrize("data", [None, b"", b" \n\t", b"\xff", b"binary\0data", "directory"])
def test_invalid_instructions_fail_at_startup(tmp_path, data, capsys, option):
    path = tmp_path / "guide.md"
    if data == "directory":
        path.mkdir()
    elif data is not None:
        path.write_bytes(data)
    with pytest.raises(SystemExit) as exc:
        parse_args(["--acp", sys.executable, option, str(path)])
    assert exc.value.code == 2
    assert option in capsys.readouterr().err
