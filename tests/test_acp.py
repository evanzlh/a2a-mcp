"""Drive the experimental backend through MCP and an independent ACP subprocess."""

import asyncio
import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from conftest import call, serve
from mcp import Client

from a2a_mcp.bridge import Bridge
from a2a_mcp.cli import parse_args
from a2a_mcp.limits import BridgeError
from a2a_mcp.server import application
from a2a_mcp.upstream import connect


def config(cwd, *options):
    return parse_args(
        [
            "--acp",
            sys.executable,
            "--cwd",
            str(cwd),
            "--name",
            "Test ACP",
            "--description",
            "Review",
            *options,
            "--",
            str(Path(__file__).with_name("acp_worker.py")),
            "--literal",
            "one argument",
        ]
    )


@asynccontextmanager
async def backend(cfg):
    async with connect(cfg) as agent:
        bridge = Bridge(agent)
        try:
            yield bridge
        finally:
            await bridge.close()


@pytest.mark.parametrize(
    "args",
    [
        ["--acp", "missing-executable-abc"],
        ["--acp", sys.executable, "--url", "http://localhost:8080"],
        ["--acp", sys.executable, "codex"],
        ["--acp", sys.executable, "--native-files"],
        ["--acp", sys.executable, "--executable", "x"],
        ["--acp", sys.executable, "--rpc-url", "http://localhost:8080"],
        ["--url", "http://localhost:8080", "--acp-mode", "x"],
    ],
)
def test_invalid_acp_args(args):
    with pytest.raises(SystemExit):
        parse_args(args)


async def wait_progress(bridge, task):
    async with asyncio.timeout(4):
        while True:
            snap = await bridge.get(task["task_id"])
            assert snap["status"] == "working"
            if "in_progress" in snap["message"]:
                return snap
            await asyncio.sleep(0.015)


@asynccontextmanager
async def gateway(cwd, *options):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        cfg = config(cwd, "--port", str(sock.getsockname()[1]), *options)
        async with application(cfg) as app, serve(app, sock) as base:
            yield base


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_acp_mcp_real_http(tmp_path, mode, caplog):
    async with (
        gateway(tmp_path, "--acp-mode", "review") as base,
        Client(base + "/mcp", mode=mode) as client,
    ):
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert set(tools) == {"get_task", "cancel_task", "get_agent_card", "send_message"}
        assert "Test ACP — Review" in tools["send_message"].description
        card = await call(client, "get_agent_card")
        assert card == {"name": "Test ACP", "description": "Review"}
        send = dict(message="first", request_id="retry")
        a = await call(client, "send_message", **send)
        assert a["status"] == "working"
        assert a == await call(client, "send_message", **send)
        res = await call(client, "get_task", task_id=a["task_id"], wait_seconds=5)
        assert res["status"] == "completed" and res["message"] == "1 review first"
        assert "NOT_FOR_CLIENTS" not in str(res)
        b = await call(client, "send_message", message="second", context_id=a["context_id"])
        assert b["context_id"] == a["context_id"] and b["task_id"] != a["task_id"]
        res = await call(client, "get_task", task_id=b["task_id"], wait_seconds=5)
        assert res["message"] == "2 review second"
        assert "Unhandled error" not in caplog.text


async def test_acp_progress_cancel_and_concurrency(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_AUTH_TOKEN", "test-bridge")
    monkeypatch.setenv("A2A_AUTH_TOKEN", "test-upstream")
    async with backend(config(tmp_path)) as bridge:
        a = await bridge.send("hold")
        progress = await wait_progress(bridge, a)
        assert "read" in progress["message"] and "NOT_FOR_CLIENTS" not in str(progress)
        with pytest.raises(BridgeError, match="busy"):
            await bridge.send("overlap", a["context_id"])
        with pytest.raises(BridgeError, match="expired"):
            await bridge.send("other", "local-session")
        with pytest.raises(BridgeError, match="context_id"):
            await bridge.send("follow", task_id=a["task_id"])
        waiter = asyncio.create_task(bridge.get(a["task_id"], 5))
        b = await bridge.send("parallel")
        assert (await bridge.get(b["task_id"], 5))["message"] == "1 unspecified parallel"
        assert not waiter.done()
        assert (await bridge.cancel(a["task_id"]))["status"] == "canceled"
        assert (await waiter)["status"] == "canceled"
        assert (tmp_path / "canceled").exists()
        with pytest.raises(BridgeError, match="expired"):
            await bridge.send("later", a["context_id"])
        assert (await bridge.cancel(b["task_id"]))["status"] == "completed"


@pytest.mark.parametrize(("args", "answer"), [([], "reject_once"), (["--yolo"], "allow_once")])
async def test_acp_permission_policy(tmp_path, args, answer):
    async with backend(config(tmp_path, *args)) as bridge:
        task = await bridge.send("permission")
        res = await bridge.get(task["task_id"], 5)
        assert res["message"] == f"1 unspecified id-{answer}"


@pytest.mark.parametrize(("args", "text"), [([], "exit"), (["--acp-mode", "bad"], "do not run")])
async def test_acp_failure_is_sanitized(tmp_path, args, text):
    async with backend(config(tmp_path, *args)) as bridge:
        task = await bridge.send(text)
        result = await bridge.get(task["task_id"], 5)
        assert result["status"] == "failed"
        assert "NOT_FOR_CLIENTS" not in str(result)
        with pytest.raises(BridgeError, match="expired"):
            await bridge.send("more", task["context_id"])


async def test_acp_eviction(tmp_path):
    async with backend(config(tmp_path, "--max-concurrent", "1")) as bridge:
        a = await bridge.send("hello")
        result = await bridge.get(a["task_id"], 5)
        b = await bridge.send("new")
        assert (await bridge.get(b["task_id"], 5))["message"] == "1 unspecified new"
        assert (await bridge.get(a["task_id"])) == result
        with pytest.raises(BridgeError, match="expired"):
            await bridge.send("stale", a["context_id"])


async def test_acp_shared_files(tmp_path):
    async with (
        gateway(tmp_path, "--file-mode", "shared", "--file-dir", str(tmp_path / "store")) as base,
        Client(base + "/mcp") as client,
    ):
        upload = await call(client, "prepare_upload", filename="input.bin")
        async with httpx.AsyncClient(trust_env=False) as http:
            response = await http.put(upload["upload_url"], content=b"acp-input")
            assert response.status_code == 201
        task = await call(
            client, "send_message", message="file", files=[upload["file"]], accept_files=True
        )
        res = await call(client, "get_task", task_id=task["task_id"], wait_seconds=5)
        assert res["message"] == "1 unspecified published"
        (file,) = res["files"]
        assert file["name"] == "out.txt"
        async with httpx.AsyncClient(trust_env=False) as http:
            response = await http.get(file["ref"])
            assert response.content == b"tupni-pca"


async def test_acp_poll_timeout_does_not_cancel_worker(tmp_path):
    async with backend(config(tmp_path, "--task-timeout", "1.5")) as bridge:
        task = await bridge.send("hold")
        await wait_progress(bridge, task)
        snap = await bridge.get(task["task_id"], wait_seconds=1)
        assert snap["status"] == "working" and "read" in snap["message"]
        result = await bridge.get(task["task_id"], wait_seconds=3)
        assert result["status"] == "canceled"
    assert (tmp_path / "canceled").exists()


async def test_acp_expires_context_and_task(tmp_path):
    async with backend(config(tmp_path, "--request-ttl", "1")) as bridge:
        task = await bridge.send("test")
        await bridge.get(task["task_id"], 5)
        await asyncio.sleep(1.05)
        with pytest.raises(BridgeError, match="expired"):
            await bridge.get(task["task_id"])
        with pytest.raises(BridgeError, match="expired"):
            await bridge.send("more", task["context_id"])


async def test_acp_shutdown_cancels_active_session(tmp_path):
    async with backend(config(tmp_path)) as bridge:
        task = await bridge.send("hold")
        await wait_progress(bridge, task)
    assert (tmp_path / "canceled").exists()
