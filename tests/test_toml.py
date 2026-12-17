"""TOML and command-line settings share the same execution path."""

import json
import socket
import sys
from pathlib import Path

import pytest
from conftest import call, serve
from mcp import Client

from a2a_mcp.cli import parse_args
from a2a_mcp.server import application


@pytest.fixture
def config(tmp_path, monkeypatch):
    root = tmp_path / "workers"
    root.mkdir()
    monkeypatch.chdir(tmp_path)
    return root / "worker.toml"


def test_example_from_another_directory(config, monkeypatch):
    repo = Path(__file__).resolve().parents[1]
    (config.parent / "codex-acp").touch(mode=0o700)
    monkeypatch.setenv("PATH", str(config.parent))
    cfg = parse_args(["--config", str(repo / "examples/worker.toml"), "--port", "8012"])
    assert cfg.agent.cwd == repo and cfg.agent.mode == "read-only"
    assert cfg.agent.name == "Code Reviewer" and cfg.port == 8012
    assert "请提供" in cfg.instructions and "触发条件" in cfg.system_prompt


def test_all_groups_match_cli(config, monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "test-token")
    root = config.parent
    (root / "project").mkdir()
    (root / "guide.md").write_text("public guide", encoding="utf-8-sig")
    (root / "prompt.md").write_text("private prompt")
    config.write_text(
        f"""[agent]
command = {json.dumps(sys.executable)}
cwd = "project"
args = ["--literal", "one argument"]
permission_mode = "yolo"
acp_mode = "review"
system_prompt_file = "prompt.md"
system_prompt_strict = true
[card]
name = "Reviewer"
description = "Review code"
instructions_file = "guide.md"
[server]
host = "0.0.0.0"
port = 8123
public_url = "https://example.org"
state_dir = "state"
[task]
timeout = 75.5
max_timeout = 100
request_timeout = 1.5
request_ttl = 420
max_concurrent = 2
rate_limit = 10
[files]
mode = "http"
dir = "storage"
max_file_size = 4096
storage_limit = "1GB"
ttl = 30
[ssh]
reverse = "user@host"
remote_port = 18011
""",
        encoding="utf-8-sig",
    )
    cfg = parse_args(["--config", "workers/worker.toml"])
    cli = parse_args(
        [
            "--acp",
            sys.executable,
            "--cwd",
            str(root / "project"),
            "--yolo",
            "--acp-mode",
            "review",
            "--system-prompt",
            str(root / "prompt.md"),
            "--system-prompt-strict",
            "--name",
            "Reviewer",
            "--description",
            "Review code",
            "--instructions",
            str(root / "guide.md"),
            "--host",
            "0.0.0.0",
            "--port",
            "8123",
            "--public-url",
            "https://example.org",
            "--state-dir",
            str(root / "state"),
            "--task-timeout",
            "75.5",
            "--max-task-timeout",
            "100",
            "--request-timeout",
            "1.5",
            "--request-ttl",
            "420",
            "--max-concurrent",
            "2",
            "--rate-limit",
            "10",
            "--enable-files",
            "--file-dir",
            str(root / "storage"),
            "--max-file-size",
            "4KB",
            "--storage-limit",
            "1GB",
            "--file-ttl",
            "30",
            "--ssh-reverse",
            "user@host",
            "--ssh-remote-port",
            "18011",
            "--",
            "--literal",
            "one argument",
        ]
    )
    assert cfg == cli
    assert cfg.instructions == "public guide" and cfg.system_prompt == "private prompt"
    assert "test-token" not in repr(cfg) and "private prompt" not in repr(cfg)


def test_explicit_overrides_even_when_equal_to_defaults(config):
    config.write_text("""[agent]
type = "codex"
cwd = "unused"
system_prompt = "from TOML"
system_prompt_strict = true
permission_mode = "yolo"
args = ["--original"]
[card]
instructions_file = "missing.md"
[server]
port = 8123
[files]
mode = "shared"
[task]
timeout = 90
max_timeout = 100
""")
    Path("prompt.md").write_text("from CLI")
    Path("public.md").write_text("public")
    cfg = parse_args(
        [
            "--port",
            "9000",
            "--config",
            str(config),
            "--acp",
            sys.executable,
            "--file-mode",
            "off",
            "--permission-mode",
            "default",
            "--cwd",
            ".",
            "--system-prompt",
            "prompt.md",
            "--no-system-prompt-strict",
            "--instructions",
            "public.md",
            "--max-task-timeout",
            "7200",
            "--",
            "--config",
            "literal",
            "--port",
            "8080",
        ]
    )
    assert cfg.agent.cwd == Path.cwd()
    assert cfg.agent.command == (sys.executable, "--config", "literal", "--port", "8080")
    assert cfg.agent.permission_mode == "default" and cfg.file_mode == "off"
    assert cfg.system_prompt == "from CLI" and not cfg.system_prompt_strict
    assert cfg.instructions == "public" and cfg.port == 9000
    assert (cfg.task_timeout, cfg.max_task_timeout) == (90, 7200)


def test_preset_override_and_empty_argv(config, monkeypatch):
    (config.parent / "codex-acp").touch(mode=0o700)
    monkeypatch.setenv("PATH", str(config.parent))
    config.write_text('[agent]\ncommand="no-such-command"\nargs=["--debug"]')
    cfg = parse_args(["codex", "--config", str(config), "--enable-files", "--yolo", "--"])
    assert cfg.agent.command == (str(config.parent / "codex-acp"),)
    assert cfg.agent.permission_mode == "yolo" and cfg.file_mode == "http"


def test_explicit_file_only_and_relative_command(config, monkeypatch):
    Path("worker.toml").write_text("broken!")
    assert parse_args(["--acp", sys.executable]).agent.cwd == Path.cwd()
    (config.parent / "peer").touch(mode=0o700)
    monkeypatch.setenv("HOME", str(config.parent))
    config.write_text('[agent]\ncommand="./peer"\ncwd="~"\nargs=["$HOME", "a b"]')
    cfg = parse_args(["--config", "~/worker.toml"])
    assert cfg.agent.command == (str(config.parent / "peer"), "$HOME", "a b")
    assert cfg.agent.cwd == config.parent


async def test_inline_prompts_through_mcp(config, monkeypatch):
    monkeypatch.setenv("TEST_ACP_PROMPT_SUPPORT", "native")
    worker = Path(__file__).with_name("acp_worker.py").resolve()
    config.write_text(
        f"""[agent]
command = {json.dumps(sys.executable)}
args = [{json.dumps(str(worker))}, "--literal", "one argument"]
cwd = "."
system_prompt = '''
# Private instructions
只读审查。
'''
system_prompt_strict = true
[card]
name = "Reviewer"
description = "Review code"
instructions = '''
# Public guide
请提供提交 ID。
'''
""",
        encoding="utf-8",
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        cfg = parse_args(["--config", str(config), "--port", str(sock.getsockname()[1])])
        config.unlink()
        async with (
            application(cfg) as app,
            serve(app, sock) as base,
            Client(base + "/mcp") as client,
        ):
            index = str(await client.list_tools()) + client.instructions
            assert "Reviewer — Review code" in index and "Public guide" not in index
            card = await call(client, "get_agent_card")
            assert card["instructions"] == "# Public guide\n请提供提交 ID。\n"
            task = await call(client, "send_message", message="review")
            done = await call(client, "get_task", task_id=task["task_id"], wait_seconds=5)
            assert done["status"] == "completed" and done["system_prompt_delivery"] == "acp_append"
            assert "Private instructions" not in index + str(card) + str(done)
    frames = (config.parent / "requests.jsonl").read_text().splitlines()
    params = dict(json.loads(line) for line in frames)["session/new"]
    assert params["systemPrompt"]["content"][0]["text"] == "# Private instructions\n只读审查。\n"
    assert "Public guide" not in str(frames)


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("[agent", "invalid TOML"),
        ('agent.type="unknown"', "agent.type"),
        ('agent.type="codex"\nagent.command="peer"', "mutually exclusive"),
        ('agent.args="--flag"', "agent.args"),
        ('agent.args=["arg", false]', "agent.args"),
        (
            'agent.system_prompt="private-marker"\nagent.system_prompt_file="a.md"',
            "mutually exclusive",
        ),
        ('card.instructions="guide"\ncard.instructions_file="a.md"', "mutually exclusive"),
        ('card.instructions_file="missing.md"', "missing.md"),
        ('agent.system_prompt_file="."', "regular file"),
        ('agent.system_prompt_strict="false"', "agent.system_prompt_strict"),
        ("agent.system_prompt_strict=true", "requires --system-prompt"),
        ('agent.system_prompt="  "', "agent.system_prompt"),
        ('card.instructions="private-marker\\u0000"', "card.instructions"),
        ('agent.permission_mode="allow"', "agent.permission_mode"),
        ("server.port=true", "server.port"),
        ("server.port=65536", "port"),
        ('server.host="0.0.0.0"', "MCP_AUTH_TOKEN"),
        ('server.mcp_token="private-marker"', "server.mcp_token"),
        ("server.porrt=8011", "server.porrt"),
        ('secrets.key="private-marker"', "secrets"),
        ("task.timeout=inf", "task.timeout"),
        ("task.timeout=21\ntask.max_timeout=20", "--task-timeout"),
        ('files.max_file_size="3MiX"', "size"),
        ('files.mode="shared"', "--file-dir"),
        ('files.mode="unknown"', "files.mode"),
        ("ssh.remote_port=1234", "--ssh-reverse"),
        ('ssh.reverse="remote"', "MCP_AUTH_TOKEN"),
    ],
)
def test_invalid_config_fails_at_startup(config, text, error, capsys):
    config.write_text(text)
    with pytest.raises(SystemExit) as raised:
        parse_args(["--config", str(config), "--acp", sys.executable])
    assert raised.value.code == 2
    err = capsys.readouterr().err
    assert error in err
    assert "private-marker" not in err


def test_invalid_or_missing_file_and_agent(config, capsys):
    for path in (config, config.parent):
        with pytest.raises(SystemExit):
            parse_args(["--config", str(path)])
        assert "regular file" in capsys.readouterr().err
    config.write_bytes(b"\xff")
    with pytest.raises(SystemExit):
        parse_args(["--config", str(config)])
    assert "UTF-8" in capsys.readouterr().err
    config.write_text("[server]\nport = 8011")
    with pytest.raises(SystemExit):
        parse_args(["--config", str(config)])
    assert "agent.type" in capsys.readouterr().err
    assert parse_args(["--config", str(config), "--acp", sys.executable]).port == 8011
