import asyncio

import pytest
from a2a.types import a2a_pb2 as a2a
from conftest import serve
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from a2a_mcp.bridge import Bridge
from a2a_mcp.cli import parse_args
from a2a_mcp.config import Settings
from a2a_mcp.limits import BridgeError
from a2a_mcp.upstream import connect


def rpc_app(handler, legacy=False, streaming=False):
    async def card(request):
        data = {
            "name": "Minimal agent",
            "description": "A simple card",
            "capabilities": {"streaming": streaming},
        }
        if legacy:
            data.update(url="/agent", protocolVersion="0.3.0")
        else:
            data.update(
                supportedInterfaces=[
                    {"protocolBinding": "JSONRPC", "protocolVersion": "1.0", "url": "/agent"}
                ]
            )
        return JSONResponse(data)

    async def rpc(request):
        req = await request.json()
        result = await handler(req["method"], req["params"])
        return JSONResponse({"jsonrpc": "2.0", "id": req["id"], **result})

    return Starlette(
        routes=[Route("/.well-known/agent-card.json", card), Route("/agent", rpc, methods=["POST"])]
    )


@pytest.mark.parametrize("legacy", [False, True])
async def test_direct_message(legacy):
    requests = []

    async def respond(method, params):
        requests.append((method, params))
        msg = {"messageId": "m1", "contextId": "c1", "parts": [{"text": "OK"}]}
        if legacy:
            msg["parts"][0]["kind"] = "text"
            return {"result": dict(msg, kind="message", role="agent")}
        return {"result": {"message": dict(msg, role="ROLE_AGENT")}}

    async with serve(rpc_app(respond, legacy)) as url, connect(Settings(url)) as upstream:
        bridge = Bridge(upstream)
        reply = await bridge.send("hello", request_id="run-1")
        assert reply == dict(status="completed", message="OK", message_id="m1", context_id="c1")
        method, params = requests[0]
        assert method == ("message/send" if legacy else "SendMessage")
        assert params["message"]["messageId"] == "run-1"
        if legacy:
            assert params["configuration"]["blocking"] is False
        else:
            assert params["configuration"]["returnImmediately"] is True
        await bridge.close()


async def test_direct_file_message_includes_download_guidance(tmp_path):
    link = "https://example.com/result.csv"

    async def respond(method, params):
        message = {
            "role": "ROLE_AGENT",
            "messageId": "m1",
            "parts": [{"url": link, "filename": "result.csv"}],
        }
        return {"result": {"message": message}}

    async with (
        serve(rpc_app(respond)) as url,
        connect(Settings(url, file_mode="http", file_dir=tmp_path)) as upstream,
    ):
        bridge = Bridge(upstream)
        try:
            reply = await bridge.send("Get the report")
            assert reply["status"] == "completed" and "task_id" not in reply
            assert reply["files"][0]["ref"] == link
            assert "HTTP GET" in reply["instructions"] and link not in reply["instructions"]
        finally:
            await bridge.close()


async def test_unconfirmed_submission_never_retried():
    calls = []

    async def reply(method, params):
        calls.append(method)
        await asyncio.sleep(0.18)
        return {"result": {}}

    async with (
        serve(rpc_app(reply)) as url,
        connect(Settings(url, request_timeout=0.08)) as upstream,
    ):
        bridge = Bridge(upstream)
        for _ in range(2):
            with pytest.raises(BridgeError, match="submission_unknown"):
                await bridge.send("hello", request_id="same")
        assert calls == ["SendMessage"]
        await bridge.close()


async def test_abandoned_caller_can_recover_without_reexecution():
    accepted = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def reply(method, params):
        calls.append(method)
        accepted.set()
        await release.wait()
        return {"result": {"task": {"id": "t1", "status": {"state": "TASK_STATE_COMPLETED"}}}}

    async with serve(rpc_app(reply)) as url, connect(Settings(url)) as upstream:
        bridge = Bridge(upstream)
        client = asyncio.create_task(bridge.send("x", request_id="same"))
        await asyncio.wait_for(accepted.wait(), 2)
        client.cancel()
        with pytest.raises(asyncio.CancelledError):
            await client
        release.set()
        recovered = await bridge.send("x", request_id="same")
        assert recovered["task_id"] == "t1"
        assert calls == ["SendMessage"]
        await bridge.close()


async def test_subscription_unavailable_uses_snapshot():
    methods = []

    async def reply(method, params):
        methods.append(method)
        if method == "SubscribeToTask":
            return {"error": {"code": -32601, "message": "not supported"}}
        state = "WORKING" if methods.count("GetTask") < 3 else "COMPLETED"
        return {"result": {"id": "t1", "status": {"state": f"TASK_STATE_{state}"}}}

    async with (
        serve(rpc_app(reply, streaming=True)) as url,
        connect(Settings(url, poll_interval=0.02)) as upstream,
    ):
        task = await upstream.get("t1", 1)
        assert methods == ["GetTask", "SubscribeToTask", "GetTask", "GetTask"]
        assert task.status.state == a2a.TASK_STATE_COMPLETED


def test_args(monkeypatch):
    base = ["--url", "http://127.0.0.1:9001"]
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    assert parse_args(base).file_mode == "off"
    for extra in [
        ["--host", "0.0.0.0"],
        ["--file-mode", "shared"],
        ["--poll-interval", "nan"],
        ["--rate-limit", "-1"],
    ]:
        with pytest.raises(SystemExit):
            parse_args(base + extra)
    monkeypatch.setenv("MCP_AUTH_TOKEN", "hidden")
    cfg = parse_args(
        base
        + [
            "--host",
            "0.0.0.0",
            "--enable-files",
            "--public-url",
            "https://me.example.com",
            "--max-file-size",
            "1GB",
        ]
    )
    assert cfg.max_file_size == 1024**3 and cfg.file_mode == "http"
    assert "hidden" not in repr(cfg)


async def test_one_second_wait_refreshes_snapshot_before_deadline():
    count = 0

    async def respond(method, params):
        nonlocal count
        count += 1
        state = "WORKING" if count == 1 else "COMPLETED"
        return {"result": {"id": "t1", "status": {"state": f"TASK_STATE_{state}"}}}

    async with serve(rpc_app(respond)) as url, connect(Settings(url)) as upstream:
        assert (await upstream.get("t1", 1)).status.state == a2a.TASK_STATE_COMPLETED


async def test_legacy_task_via_real_adapter_binding():
    from conftest import Agent, upstream_app

    agent = Agent()
    app = upstream_app(agent)

    async def legacy_card(request):
        return JSONResponse(
            {
                "name": "Legacy Agent",
                "description": "Test 0.3",
                "url": "/",
                "preferredTransport": "JSONRPC",
                "protocolVersion": "0.3.0",
                "capabilities": {"streaming": False},
            }
        )

    app.routes.insert(0, Route("/legacy.json", legacy_card))
    async with (
        serve(app) as url,
        connect(Settings(url + "/legacy.json", poll_interval=0.05)) as upstream,
    ):
        async with asyncio.timeout(3):
            task = await upstream.send([a2a.Part(text="hold")], None, None, "legacy-1")
            await agent.started.wait()
            snapshot = await upstream.get(task.id)
            assert snapshot.status.state == a2a.TASK_STATE_WORKING
            agent.release.set()
            result = await upstream.get(task.id, 1)
            assert result.status.state == a2a.TASK_STATE_COMPLETED
            assert result.artifacts[0].parts[0].text == "Got hold"
