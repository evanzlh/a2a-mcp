"""Managed mode through the real CLI, MCP SDK and a2a-adapter, with offline agent CLIs."""

import asyncio
import json
import os
import signal
import socket
import sys
from contextlib import asynccontextmanager

import pytest
from conftest import call
from mcp import Client

from a2a_mcp.cli import parse_args
from a2a_mcp.local import DRIVERS
from a2a_mcp.upstream import connect

# These replace only the last executable at the CLI boundary, not the adapter.
FAKE = """
import json,os,sys,time
from pathlib import Path

agy = sys.argv[-1].startswith("--print=")
prompt = sys.argv[-1].removeprefix("--print=") if agy else sys.stdin.read().strip()
if prompt == 'hold':
    Path("started").write_text(str(os.getpid()))
    time.sleep(30)
answer = json.dumps({"args":sys.argv[1:],"prompt":prompt,"cwd":os.getcwd(),
                     "has_token":bool(os.getenv("A2A_AUTH_TOKEN") or os.getenv("MCP_AUTH_TOKEN"))})
if agy:
    result = {"status":"SUCCESS","conversation_id":"conversation1","response":answer}
    if prompt in ("denied", "next"):
        result["denied_actions"] = [{"action":"mcp","display_name":"private-name"}]
    if prompt == "denied":
        result["response"] = ""
    else:
        for chunk in (answer[:8],answer[8:]):
            print(json.dumps({"event":"step_update","step_update":{
                "step_type":"agent_response","text_delta":chunk}}))
    print(json.dumps({"event":"result","result":result}))
elif Path(sys.argv[0]).name in ("codebuddy", "cbc"):
    print(json.dumps({"type":"system","subtype":"init","session_id":"private-id"}))
    print(json.dumps({"type":"assistant","message":{"content":[{"type":"text","text":"draft"}]}}))
    result = {"type":"result","subtype":"success","session_id":"buddy-1","result":answer}
    if prompt == "denied":
        result.update(result="",permission_denials=[{"input":"private-name"}])
    if prompt == "failed":
        result.update(is_error=True,result="private-name")
    if prompt == "resume failure":
        with open("attempts","a") as log:
            log.write("attempt")
        sys.exit(1)
    if prompt != "unfinished":
        print(json.dumps(result))
elif "--json" in sys.argv:
    print(json.dumps({"type":"thread.started","thread_id":"thread1"}))
    print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":answer}}))
else:
    print(json.dumps({"type":"assistant","message":{"content":[{"type":"text","text":answer}]}}))
    print(json.dumps({"type":"result","session_id":"session1","is_error":False}))
"""


@pytest.fixture
def local_project(tmp_path, monkeypatch):
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("A2A_AUTH_TOKEN", "not-for-local-agents")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    project = tmp_path / "test project"
    project.mkdir()
    return project


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["unknown"],
        ["codex", "--enable-files", "--native-files", "--executable", sys.executable],
        ["codex", "--url", "http://localhost:9001"],
        ["codex", "--rpc-url", "http://localhost:9001"],
        ["--url", "http://localhost:9001", "--cwd", "."],
        ["--url", "http://localhost:9001", "--", "--model", "test"],
        ["claude", "--executable", "/no/such/executable"],
        ["codex", "--cwd", "/no/such/dir", "--executable", sys.executable],
        ["codex", "--executable", sys.executable, "--", "--json"],
        ["claude", "--executable", sys.executable, "--", "--output-format=text"],
        ["codebuddy", "--executable", sys.executable, "--", "--output-format=json"],
        ["codebuddy", "--executable", sys.executable, "--", "-rabc"],
        ["codebuddy", "--executable", sys.executable, "--", "--session-id", "other"],
        ["codebuddy", "--executable", sys.executable, "--", "--no-session-persistence"],
        ["codebuddy", "--executable", sys.executable, "--", "--serve"],
        ["codebuddy", "--executable", sys.executable, "--", "mcp"],
        ["codebuddy", "--executable", sys.executable, "--model", "wrong-side"],
        ["--url", "http://localhost:9001", "--profile", "sdk"],
        ["--url", "http://localhost:9001", "--yolo"],
        ["--url", "http://localhost:9001", "--permission-mode", "default"],
        ["codex", "--executable", sys.executable, "--permission-mode", "unknown"],
        ["codex", "--executable", sys.executable, "--permission-mode", "default", "--yolo"],
    ],
)
def test_reject_invalid_source(args):
    with pytest.raises(SystemExit) as error:
        parse_args(args)
    assert error.value.code == 2


@pytest.mark.parametrize("kind", ["pi", "openclaw"])
def test_reject_unsupported_yolo(kind, capsys):
    with pytest.raises(SystemExit):
        parse_args([kind, "--executable", sys.executable, "--yolo"])
    assert f"yolo is not supported for {kind}" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("kind", "option"),
    [
        ("codex", "--sandbox=workspace-write"),
        ("codex", "-sread-only"),
        ("codex", "--dangerously-bypass-approvals-and-sandbox"),
        ("claude", "--permission-mode=plan"),
        ("antigravity", "--mode=plan"),
        ("codebuddy", "-y"),
    ],
)
def test_reject_conflicting_native_modes(kind, option, capsys):
    with pytest.raises(SystemExit):
        parse_args([kind, "--executable", sys.executable, "--yolo", "--", option])
    assert "conflicts with native" in capsys.readouterr().err


def test_codebuddy_yolo_requires_isolation_declaration(monkeypatch, capsys):
    monkeypatch.delenv("CODEBUDDY_IS_SANDBOX", raising=False)
    with pytest.raises(SystemExit):
        parse_args(["codebuddy", "--executable", sys.executable, "--yolo"])
    assert "CODEBUDDY_IS_SANDBOX=1" in capsys.readouterr().err
    assert "CODEBUDDY_IS_SANDBOX" not in os.environ


def test_yolo_retains_mcp_auth_requirement(local_project, capsys):
    with pytest.raises(SystemExit):
        parse_args(["codex", "--executable", sys.executable, "--yolo", "--host", "0.0.0.0"])
    assert "MCP_AUTH_TOKEN" in capsys.readouterr().err


@pytest.mark.parametrize("name", DRIVERS)
async def test_embedded_card(name, local_project, monkeypatch):
    # Card discovery does not start any runtime or import the optional SDK.
    if name == "dsh":
        monkeypatch.setattr("a2a_mcp.local.find_spec", lambda _: object())
    monkeypatch.setenv("MCP_AUTH_TOKEN", "mcp-secret")
    cfg = parse_args([name, "--executable", sys.executable, "--cwd", str(local_project)])
    assert not cfg.a2a_token and cfg.mcp_token == "mcp-secret"
    async with connect(cfg) as upstream:
        assert upstream.card["name"] == f"{DRIVERS[name].label} (test project)"
        assert upstream.card["skills"][0]["id"] == name


def unused_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@asynccontextmanager
async def running_cli(cli, kind, *options):
    # The port can be claimed between selection and bind. Wait for *our*
    # server's bind confirmation, never probe an unrelated listener.
    for _ in range(3):
        port = unused_port()
        proc = await asyncio.create_subprocess_exec(
            cli, kind, "--port", str(port), *options, stderr=asyncio.subprocess.PIPE
        )
        try:
            log = bytearray()
            async with asyncio.timeout(12):
                async for line in proc.stderr:
                    log.extend(line)
                    if b"Uvicorn running on" in line:
                        break
                else:
                    await proc.wait()
                    if b"address already in use" in log.lower():
                        continue
                    raise AssertionError(log.decode(errors="replace"))
            yield proc, port, log
            return
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    raise AssertionError("Could not bind a test port after three attempts")


@pytest.mark.skipif(os.name != "posix", reason="POSIX executable and signal test")
@pytest.mark.parametrize("kind", ["codex", "claude", "antigravity", "codebuddy"])
@pytest.mark.parametrize("yolo", [False, True])
async def test_managed_cli(kind, local_project, monkeypatch, yolo):
    for key in (
        "A2A_CODEX_BYPASS_APPROVALS",
        "A2A_CODEX_SKIP_GIT_CHECK",
        "A2A_CLAUDE_SKIP_PERMISSIONS",
        "A2A_ANTIGRAVITY_SKIP_PERMISSIONS",
    ):
        monkeypatch.delenv(key, raising=False)
    if kind == "codebuddy":
        monkeypatch.setenv("CODEBUDDY_IS_SANDBOX", "1")
    executable = local_project.parent / DRIVERS[kind].command
    executable.write_text("#!/usr/bin/env python3\n" + FAKE)
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(local_project.parent) + os.pathsep + os.environ["PATH"])
    cli = os.environ.get("BRIDGE_UNDER_TEST", "a2a-mcp")
    # Never discover project files implicitly. Only Codex is given a public guide.
    guide = local_project / "AGENT.md"
    guide.write_text("Private project instructions", encoding="utf-8")
    public = local_project.parent / "public guide.md"
    markdown = "## 委派建议\n\n提供待审查的分支和测试步骤。\n"
    public.write_text(markdown, encoding="utf-8")
    options = ["--instructions", str(public)] if kind == "codex" else []
    async with running_cli(
        cli,
        kind,
        "--cwd",
        str(local_project),
        "--poll-interval",
        "0.04",
        "--name",
        "Managed agent",
        "--description",
        "Only this project",
        *options,
        *(["--yolo"] if yolo else []),
        "--",
        "--model",
        "one value",
    ) as (proc, port, log):
        assert (b"YOLO enabled" in log) is yolo
        async with Client(f"http://127.0.0.1:{port}/mcp") as client:
            public.unlink()
            expected = {"name": "Managed agent", "description": "Only this project"}
            if options:
                expected["instructions"] = markdown
            result = await client.call_tool("get_agent_card", {})
            assert result.structured_content == expected
            assert result.content[0].text == (
                markdown if options else "# Managed agent\n\nOnly this project"
            )
            assert "委派建议" not in str(await client.list_tools()) + client.instructions
            task = await call(client, "send_message", message="first")
            completed = await client.call_tool(
                "get_task", {"task_id": task["task_id"], "wait_seconds": 3}
            )
            result = completed.structured_content
            assert result["status"] == "completed", result
            parts = result["artifacts"][0]["parts"]
            assert "".join(p["text"] for p in parts) == result["message"]
            assert json.loads(completed.content[0].text) == {
                k: v for k, v in result.items() if k != "artifacts"
            }
            reply = json.loads(result["message"])
            assert not reply["has_token"]
            assert reply["prompt"] == "first" and reply["cwd"] == str(local_project)
            assert "--instructions" not in reply["args"] and str(public) not in reply["args"]
            assert reply["args"][reply["args"].index("--model") + 1] == "one value"
            follow = await call(
                client, "send_message", message="next", context_id=task["context_id"]
            )
            result = await call(client, "get_task", task_id=follow["task_id"], wait_seconds=3)
            sessions = {
                "codex": "thread1",
                "claude": "session1",
                "antigravity": "conversation1",
                "codebuddy": "buddy-1",
            }
            assert sessions[kind] in json.loads(result["message"])["args"]
            flag = (
                "--dangerously-bypass-approvals-and-sandbox"
                if kind == "codex"
                else "--dangerously-skip-permissions"
            )
            for args in (reply["args"], json.loads(result["message"])["args"]):
                assert args.count(flag) == int(yolo)
                assert "--skip-git-repo-check" not in args
            if kind == "codebuddy":
                assert reply["args"][-3:] == ["-p", "--output-format", "stream-json"]
                assert json.loads(result["message"])["args"][-2:] == ["--resume", "buddy-1"]
                for prompt in ("failed", "unfinished", "resume failure"):
                    rejected = await call(
                        client, "send_message", message=prompt, context_id=task["context_id"]
                    )
                    error = await call(
                        client, "get_task", task_id=rejected["task_id"], wait_seconds=3
                    )
                    assert error["status"] == "failed"
                    assert "private-name" not in str(error) and "draft" not in str(error)
                assert (local_project / "attempts").read_text() == "attempt"
                other = await call(client, "send_message", message="other")
                fresh = await call(client, "get_task", task_id=other["task_id"], wait_seconds=3)
                assert "--resume" not in json.loads(fresh["message"])["args"]
            if kind in ("antigravity", "codebuddy"):
                denied = await call(client, "send_message", message="denied")
                failure = await call(client, "get_task", task_id=denied["task_id"], wait_seconds=3)
                assert failure["status"] == "failed"
                assert "permission denial" in failure["message"]
                assert "private-name" not in str(failure)
            hold = await call(client, "send_message", message="hold")
            assert hold["status"] in ("submitted", "working")
            marker = local_project / "started"
            async with asyncio.timeout(5):
                while not await asyncio.to_thread(marker.exists):  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
            pid = int(await asyncio.to_thread(marker.read_text))
            if kind in ("claude", "codebuddy"):
                assert (await call(client, "cancel_task", task_id=hold["task_id"]))[
                    "status"
                ] == "canceled"
        proc.send_signal(signal.SIGTERM if kind == "codex" else signal.SIGINT)
        assert await asyncio.wait_for(proc.wait(), 8) == 0
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


@pytest.mark.skipif(os.name != "posix", reason="POSIX executable test")
def test_codebuddy_fallback(local_project, monkeypatch):
    executable = local_project / "cbc"
    executable.write_text("#!/bin/sh\nexit 1\n")
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(local_project))
    cfg = parse_args(["codebuddy"])
    assert cfg.agent.command == (str(executable),)
    with pytest.raises(SystemExit):
        parse_args(["codebuddy", "--executable", "missing"])


@pytest.mark.parametrize(
    ("artifact", "duplicate"),
    [
        ({"parts": [{"text": "A"}, {"text": "B"}]}, True),
        ({"parts": [{"text": "A"}, {"text": "B!"}]}, False),
        ({"name": "report", "parts": [{"text": "AB"}]}, False),
        ({"metadata": {"source": "test"}, "parts": [{"text": "AB"}]}, False),
        ({"parts": [{"text": "AB", "filename": "report.txt"}]}, False),
        ({"parts": [{"text": "AB"}, {"url": "https://example.org/report"}]}, False),
    ],
)
def test_keep_distinct_artifacts(artifact, duplicate):
    from a2a_mcp.server import _has_repeated_reply

    assert _has_repeated_reply({"message": "AB", "artifacts": [artifact]}) is duplicate
    assert not _has_repeated_reply({"message": "AB", "artifacts": [artifact, artifact]})


@pytest.mark.skipif(os.name != "posix", reason="POSIX executable test")
async def test_local_secrets_and_file_instructions(local_project, monkeypatch):
    from a2a_mcp.bridge import Bridge

    executable = local_project / "my codex"
    executable.write_text("#!/usr/bin/env python3\n" + FAKE)
    executable.chmod(0o700)
    monkeypatch.setenv("MCP_AUTH_TOKEN", "inbound-secret")
    cfg = parse_args(
        [
            "codex",
            "--cwd",
            str(local_project),
            "--executable",
            str(executable),
            "--enable-files",
            "--file-dir",
            str(local_project / "files"),
            "--poll-interval",
            "0.05",
        ]
    )
    async with connect(cfg) as upstream:
        bridge = Bridge(upstream)
        try:
            task = await bridge.send("generate", accept_files=True)
            result = await bridge.get(task["task_id"], wait_seconds=3)
            echoed = json.loads(result["message"])
            assert not echoed["has_token"]
            assert "<file_exchange>" in echoed["prompt"]
            assert result["file_warnings"]
        finally:
            await bridge.close()
