"""Drive the experimental backend through MCP and an independent ACP subprocess."""

import asyncio
import os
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
        assert res.get("permission_denied", False) == (answer == "reject_once")
        next_task = await bridge.send("ok", task["context_id"])
        assert "permission_denied" not in await bridge.get(next_task["task_id"], 5)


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


@pytest.mark.parametrize("transfer", ["shared", "http"])
async def test_acp_files(tmp_path, transfer):
    async with (
        gateway(tmp_path, "--file-mode", transfer, "--file-dir", str(tmp_path / "store")) as base,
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
        assert "HTTP GET" in res["instructions"]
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


@pytest.mark.parametrize("capability", ["load", "resume", "broken"])
async def test_acp_restore_evicted_context(tmp_path, monkeypatch, capability):
    monkeypatch.setenv("TEST_ACP_VARIANT", capability)
    async with backend(config(tmp_path, "--max-concurrent", "1", "--acp-mode", "review")) as bridge:
        a = await bridge.send("first")
        await bridge.get(a["task_id"], 5)
        b = await bridge.send("another")
        await bridge.get(b["task_id"], 5)
        c = await bridge.send("continued", a["context_id"])
        result = await bridge.get(c["task_id"], 5)
        assert result["context_id"] == a["context_id"]
        if capability == "broken":
            assert result["status"] == "failed" and "restore" in result["message"]
            assert "NOT_FOR_CLIENTS" not in str(result)
        else:
            assert result["message"] == "2 review continued"


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
async def test_acp_cancel_stops_helper(tmp_path):
    async with backend(config(tmp_path)) as bridge:
        task = await bridge.send("child")
        await wait_progress(bridge, task)
        assert (await bridge.cancel(task["task_id"]))["status"] == "canceled"
        assert (tmp_path / "canceled").exists()
        await asyncio.sleep(1.2)
        assert not (tmp_path / "survived").exists()


@pytest.mark.parametrize(("variant", "message"), [("auth", "authentication"), ("v2", "version")])
async def test_acp_handshake_failures(tmp_path, monkeypatch, variant, message):
    monkeypatch.setenv("TEST_ACP_VARIANT", variant)
    async with backend(config(tmp_path)) as bridge:
        task = await bridge.send("never")
        result = await bridge.get(task["task_id"], 5)
        assert result["status"] == "failed" and message in result["message"]
        assert "NOT_FOR_CLIENTS" not in str(result)


async def test_acp_duplicate_submit_and_disconnected_waiter(tmp_path):
    async with backend(config(tmp_path)) as bridge:
        replies = await asyncio.gather(*(bridge.send("hold", request_id="same") for _ in range(32)))
        task = replies[0]
        assert all(item == task for item in replies)
        await wait_progress(bridge, task)
        waiter = asyncio.create_task(bridge.get(task["task_id"], 10))
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert await bridge.send("hold", request_id="same") == task
        assert (await bridge.get(task["task_id"]))["status"] == "working"
        assert (await bridge.cancel(task["task_id"]))["status"] == "canceled"


async def test_acp_never_grants_permanent_access(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_ACP_VARIANT", "permanent")
    async with backend(config(tmp_path, "--yolo")) as bridge:
        task = await bridge.send("permission")
        result = await bridge.get(task["task_id"], 5)
        assert result["permission_denied"] and result["message"].endswith("cancelled")


@pytest.mark.parametrize(
    ("reason", "state"),
    [("refusal", "failed"), ("max_tokens", "failed"), ("cancelled", "canceled")],
)
async def test_acp_stop_reason(tmp_path, monkeypatch, reason, state):
    monkeypatch.setenv("TEST_ACP_VARIANT", reason)
    async with backend(config(tmp_path)) as bridge:
        task = await bridge.send("partial")
        result = await bridge.get(task["task_id"], 5)
        assert result["status"] == state
        assert "partial" not in result["message"]


async def test_acp_oversize_reply_and_recovery(tmp_path):
    async with backend(config(tmp_path)) as bridge:
        first = await bridge.send("large")
        result = await bridge.get(first["task_id"], 5)
        assert result["status"] == "failed" and "too large" in result["message"]
        second = await bridge.send("ok", first["context_id"])
        assert (await bridge.get(second["task_id"], 5))["message"] == "2 unspecified ok"


async def test_acp_and_url_can_load_without_adapter():
    # conftest imports the adapter to provide an independent A2A fixture.
    # Check import isolation in a fresh Python process.
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        """
import sys
sys.modules['a2a_adapter'] = None
from a2a_mcp.cli import parse_args
from a2a_mcp.acp_backend import AcpBackend
from a2a_mcp.server import application
parse_args(['--acp',sys.executable])
parse_args(['--url','http://localhost:19001'])
""",
    )
    assert await process.wait() == 0


async def test_acp_full_capacity_replay_and_history_bound(tmp_path):
    from a2a_mcp.acp_backend import _MAX_TASKS

    workers = 8
    cfg = config(tmp_path, "--max-concurrent", str(workers), "--rate-limit", str(_MAX_TASKS + 1))
    async with backend(cfg) as bridge:

        async def sequence(index):
            context = None
            for turn, key in enumerate(range(index, _MAX_TASKS, workers), 1):
                message = f"worker-{index}-{key}"
                a, b = await asyncio.gather(
                    bridge.send(message, context, request_id=message),
                    bridge.send(message, context, request_id=message),
                )
                assert a == b
                context = context or a["context_id"]
                assert a["context_id"] == context
                result = await bridge.get(a["task_id"], 5)
                assert result["message"] == f"{turn} unspecified {message}"

        async with asyncio.TaskGroup() as group:
            for index in range(workers):
                group.create_task(sequence(index))
        assert len(bridge.upstream.turns) == _MAX_TASKS
        assert len(bridge.upstream.jobs) == workers
        with pytest.raises(BridgeError, match="history is full"):
            await bridge.send("overflow")
    assert not bridge.upstream.jobs
