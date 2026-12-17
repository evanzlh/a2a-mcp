"""All eight presets launch the same ACP backend, including the installed wheel."""

import asyncio
import os
import sys
from pathlib import Path

import pytest
from conftest import call
from mcp import Client

from a2a_mcp.cli import parse_args
from a2a_mcp.local import PRESETS

COMMANDS = {
    "codex": ["codex-acp"],
    "claude": ["claude-agent-acp"],
    "antigravity": ["agy", "acp"],
    "pi": ["pi-acp"],
    "omp": ["omp", "acp"],
    "codebuddy": ["codebuddy", "--acp"],
    "dsh": ["dsh", "--profile", "acp"],
    "openclaw": ["openclaw", "acp"],
}


def test_only_acp_presets():
    assert set(PRESETS) == set(COMMANDS)


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--url", "http://localhost:9011"],
        ["--rpc-url", "https://example.org"],
        ["--native-files"],
        ["--poll-interval", "1"],
        ["--host", "0.0.0.0"],
        ["--public-url", "https://server.invalid"],
        ["--file-mode", "shared"],
        ["--task-timeout", "nan"],
        ["--task-timeout", "0"],
        ["--max-task-timeout", "inf"],
        ["--max-task-timeout", "-1"],
        ["--task-timeout", "123", "--max-task-timeout", "122"],
        ["--request-timeout", "inf"],
        ["--max-concurrent", "0"],
        ["--port", "65536"],
        ["--rate-limit", "-1"],
        ["--acp-mode", "  "],
        ["--permission-mode", "default", "--yolo"],
    ],
)
def test_invalid_args(args):
    with pytest.raises(SystemExit):
        parse_args(["--acp", sys.executable, *args] if args else [])


def test_task_timeout_options():
    args = ["--acp", sys.executable]
    cfg = parse_args(args)
    assert (cfg.task_timeout, cfg.max_task_timeout) == (1800, 7200)
    cfg = parse_args([*args, "--task-timeout", "9000", "--max-task-timeout", "9000"])
    assert (cfg.task_timeout, cfg.max_task_timeout) == (9000, 9000)


def test_public_access_and_private_arguments(monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "hidden")
    cfg = parse_args(
        [
            "--acp",
            sys.executable,
            "--host",
            "0.0.0.0",
            "--enable-files",
            "--public-url",
            "https://me.example.com",
            "--max-file-size",
            "1GB",
            "--",
            "--provider",
            "private-value",
        ]
    )
    assert cfg.max_file_size == 1024**3 and cfg.file_mode == "http"
    assert "hidden" not in repr(cfg) and "private-value" not in repr(cfg)


def test_no_cli_fallback(tmp_path, monkeypatch, capsys):
    # An ordinary Codex CLI must never be mistaken for an ACP peer.
    monkeypatch.setenv("PATH", str(tmp_path))
    (tmp_path / "codex").touch(mode=0o700)
    with pytest.raises(SystemExit):
        parse_args(["codex"])
    assert "codex-acp" in capsys.readouterr().err


@pytest.mark.skipif(os.name != "posix", reason="POSIX executable and signal test")
@pytest.mark.parametrize("kind", COMMANDS)
async def test_managed_cli(kind, tmp_path, monkeypatch, unused_tcp_port):
    command, *prefix = COMMANDS[kind]
    fake = tmp_path / command
    worker = str(Path(__file__).with_name("acp_worker.py"))
    fake.write_text(
        f"#!{sys.executable}\n"
        "import sys, runpy\n"
        f"assert sys.argv[1:] == {[*prefix, '--literal', 'one argument']!r}\n"
        f"sys.argv = [{worker!r}, '--literal', 'one argument']\n"
        f"runpy.run_path({worker!r},run_name='__main__')\n"
    )
    fake.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("TEST_ACP_VARIANT", "resume")
    cli = os.environ.get("BRIDGE_UNDER_TEST", str(Path(sys.executable).with_name("a2a-mcp")))
    base = f"http://127.0.0.1:{unused_tcp_port}/mcp"
    context = None
    # Switch from CLI flags to the equivalent TOML after the disk checkpoint.
    config = tmp_path / "worker.toml"
    config.write_text(f"""[agent]
type = "{kind}"
acp_mode = "review"
permission_mode = "yolo"
args = ["--literal", "one argument"]
[server]
port = {unused_tcp_port}
""")
    flags = [
        kind,
        "--port",
        str(unused_tcp_port),
        "--acp-mode",
        "review",
        "--yolo",
        "--",
        "--literal",
        "one argument",
    ]
    for n, options in enumerate([flags, ["--config", str(config)]], start=1):
        proc = await asyncio.create_subprocess_exec(
            cli,
            *options,
            cwd=tmp_path,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(15):
                log = bytearray()
                async for line in proc.stderr:
                    log.extend(line)
                    if b"Uvicorn running on" in line:
                        break
                else:
                    pytest.fail(log.decode())
                assert b"YOLO enabled" in log
                async with Client(base) as client:
                    card = await call(client, "get_agent_card")
                    assert card["name"].startswith(PRESETS[kind].name)
                    fields = {"context_id": context} if context else {}
                    task = await call(client, "send_message", message="permission", **fields)
                    assert task["status"] == "working"
                    context = context or task["context_id"]
                    result = await call(client, "get_task", task_id=task["task_id"], wait_seconds=5)
                    assert result["context_id"] == context
                    assert result["message"] == f"{n} review id-allow_once", result
        finally:
            if proc.returncode is None:
                proc.terminate()
                try:
                    assert await asyncio.wait_for(proc.wait(), 8) == 0
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
                    raise
