"""Exercise native Tasks and regular tools on the same stateless HTTP endpoint."""

import asyncio
import json
from datetime import datetime

import httpx
import pytest
from conftest import call, gateway
from mcp import Client
from mcp.types import (
    HEADER_MISMATCH,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    MISSING_REQUIRED_CLIENT_CAPABILITY,
)

VERSION = "2026-07-28"
TASKS = "io.modelcontextprotocol/tasks"


async def rpc(http, method, *, tasks=True, error=None, headers=None, **params):
    meta = {
        "io.modelcontextprotocol/protocolVersion": VERSION,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {"extensions": {TASKS: {}}} if tasks else {},
    }
    routing = {
        "accept": "application/json, text/event-stream",
        "Mcp-Protocol-Version": VERSION,
        "Mcp-Method": method,
    }
    if name := params.get("name") or params.get("taskId"):
        routing["Mcp-Name"] = name
    response = await http.post(
        "/mcp",
        headers={**routing, **(headers or {})},
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {"_meta": meta, **params}},
    )
    body = response.json()
    if error is not None:
        assert body["error"]["code"] == error, body
        return body["error"]
    assert response.status_code == 200 and "result" in body, body
    return body["result"]


async def send(http, *, tasks=True, **args):
    return await rpc(http, "tools/call", name="send_message", arguments=args, tasks=tasks)


async def wait_for(http, task_id, *, progress=None):
    async with asyncio.timeout(8):
        while True:
            state = await rpc(http, "tasks/get", taskId=task_id)
            assert state["resultType"] == "complete" and state["taskId"] == task_id
            if state["status"] != "working" or (
                progress and state.get("statusMessage") == progress
            ):
                return state
            await asyncio.sleep(0.03)


@pytest.mark.parametrize("version", [None, "2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"])
async def test_legacy_client_contract(version):
    headers = {"accept": "application/json, text/event-stream"}
    async with (
        gateway() as base,
        httpx.AsyncClient(base_url=base, trust_env=False, headers=headers) as http,
    ):

        async def legacy(method, **params):
            request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            response = await http.post("/mcp", json=request)
            return response.json()

        if version:
            init = await legacy(
                "initialize",
                protocolVersion=version,
                clientInfo={"name": "test", "version": "1"},
                capabilities={},
            )
            assert init["result"]["protocolVersion"] == version
            caps = init["result"]["capabilities"]
            assert "tasks" not in caps and TASKS not in caps.get("extensions", {})
            http.headers["Mcp-Protocol-Version"] = version

        # Alternate native and legacy requests on one connection. Discovery must
        # never change a later call's behavior or the shared tool description.
        discovery = await rpc(http, "server/discover")
        assert discovery["capabilities"]["extensions"][TASKS] == {}
        native_tools = (await rpc(http, "tools/list"))["tools"]
        native_send = next(t for t in native_tools if t["name"] == "send_message")
        assert "Let the client track native MCP tasks" in native_send["description"]
        tools = (await legacy("tools/list"))["result"]["tools"]
        assert {t["name"] for t in tools} == {
            "get_agent_card",
            "send_message",
            "get_task",
            "cancel_task",
        }
        desc = next(t for t in tools if t["name"] == "send_message")["description"]
        assert "While working, poll get_task." in desc and "native MCP tasks" not in desc
        for name in ("tasks/get", "tasks/cancel", "tasks/update"):
            for params in ({}, {"taskId": "unknown", "inputResponses": {}}):
                assert (await legacy(name, **params))["error"]["code"] == METHOD_NOT_FOUND

        # Even an extension entry copied into an older envelope cannot opt it in.
        meta = {"io.modelcontextprotocol/clientCapabilities": {"extensions": {TASKS: {}}}}
        response = await legacy(
            "tools/call", name="send_message", arguments={"message": "city"}, _meta=meta
        )
        result = response["result"]
        assert "taskId" not in result and "resultType" not in result
        submitted = json.loads(result["content"][0]["text"])
        assert submitted["status"] == "working" and submitted["context_id"]
        done = await legacy(
            "tools/call",
            name="get_task",
            arguments={"task_id": submitted["task_id"], "wait_seconds": 5},
        )
        snapshot = json.loads(done["result"]["content"][0]["text"])
        assert snapshot["status"] == "completed" and snapshot["message"] == "1 unspecified city"
        assert snapshot["context_id"] == submitted["context_id"]


async def test_per_request_negotiation_and_replay(tmp_path):
    async with (
        gateway(trace=tmp_path, rate_limit=1) as base,
        httpx.AsyncClient(base_url=base, trust_env=False) as http,
        Client(base + "/mcp", mode="legacy") as legacy,
    ):
        discovery = await rpc(http, "server/discover", tasks=False)
        assert discovery["capabilities"]["extensions"][TASKS] == {}
        card = await rpc(http, "tools/call", name="get_agent_card", arguments={})
        assert card["resultType"] == "complete" and card["structuredContent"]["name"]
        args = dict(message="milestone", request_id="one-operation")
        native, regular = await asyncio.gather(send(http, **args), send(http, tasks=False, **args))
        assert native["resultType"] == "task" and native["status"] == "working"
        assert "content" not in native and "result" not in native
        assert regular["resultType"] == "complete"
        task_id = native["taskId"]
        assert regular["structuredContent"]["task_id"] == task_id
        assert await call(legacy, "send_message", **args) == regular["structuredContent"]
        assert native["ttlMs"] == 5400000 and native["pollIntervalMs"] > 0
        assert datetime.fromisoformat(native["createdAt"]).utcoffset().total_seconds() == 0
        progress = await wait_for(http, task_id, progress="已发现三次重启")
        assert progress["status"] == "working" and "result" not in progress
        assert "NOT_FOR_CLIENTS" not in str(progress)
        assert progress["createdAt"] == native["createdAt"]
        assert progress["lastUpdatedAt"] >= native["lastUpdatedAt"]
        (tmp_path / "release").touch()
        done = await wait_for(http, task_id)
        assert done["status"] == "completed"
        result = done["result"]["structuredContent"]
        assert json.loads(done["result"]["content"][0]["text"]) == result
        assert result["message"] == "Final answer" and result["status"] == "completed"
        assert result == await call(legacy, "get_task", task_id=task_id)
        assert result["context_id"] == regular["structuredContent"]["context_id"]
        again = await send(http, **args)
        assert again["taskId"] == task_id and again["status"] == "completed"
        assert again["lastUpdatedAt"] == done["lastUpdatedAt"]
        assert (await send(http, message="different", request_id="one-operation"))["isError"]


async def test_native_cancel_and_capability_checks():
    async with gateway() as base, httpx.AsyncClient(base_url=base, trust_env=False) as http:
        submitted = await send(http, tasks=False, message="hold-report", request_id="retry")
        task_id = submitted["structuredContent"]["task_id"]
        assert (await send(http, message="hold-report", request_id="retry"))["taskId"] == task_id
        for method in ("tasks/get", "tasks/update", "tasks/cancel"):
            extra = {"inputResponses": {}} if method == "tasks/update" else {}
            await rpc(
                http,
                method,
                tasks=False,
                error=MISSING_REQUIRED_CLIENT_CAPABILITY,
                taskId=task_id,
                **extra,
            )
            await rpc(http, method, error=INVALID_PARAMS, taskId="missing", **extra)
        await rpc(
            http,
            "tasks/cancel",
            error=HEADER_MISMATCH,
            headers={"Mcp-Name": "other"},
            taskId=task_id,
        )
        ack = await rpc(http, "tasks/update", taskId=task_id, inputResponses={})
        assert ack["resultType"] == "complete"
        current = await wait_for(http, task_id, progress="Checking logs")
        assert current["status"] == "working"
        for _ in range(2):
            ack = await rpc(http, "tasks/cancel", taskId=task_id)
            assert {k: v for k, v in ack.items() if k != "_meta"} == {"resultType": "complete"}
        done = await wait_for(http, task_id)
        assert done["status"] == "cancelled" and "client" in done["statusMessage"]
        assert "result" not in done and "error" not in done
        regular = await rpc(http, "tools/call", name="get_task", arguments={"task_id": task_id})
        assert regular["structuredContent"]["status"] == "canceled"
        assert regular["structuredContent"]["cancel_reason"] == "client_request"


async def test_native_timeout_and_expiry():
    async with (
        gateway(request_ttl=1) as base,
        httpx.AsyncClient(base_url=base, trust_env=False) as http,
    ):
        task = await send(http, message="hold", timeout_seconds=0.25)
        assert task["ttlMs"] == 1250
        assert task["pollIntervalMs"] < 1000
        done = await wait_for(http, task["taskId"])
        assert done["status"] == "cancelled" and "timeout" in done["statusMessage"]
        await asyncio.sleep(1.05)
        await rpc(http, "tasks/get", taskId=task["taskId"], error=INVALID_PARAMS)


async def test_native_tool_failures():
    async with (
        gateway(rate_limit=1) as base,
        httpx.AsyncClient(base_url=base, trust_env=False) as http,
    ):
        for args in ({"message": ""}, {"message": "bad", "task_id": "old"}):
            error = await send(http, **args)
            assert error["isError"] and error["resultType"] == "complete"
        task = await send(http, message="exit")
        done = await wait_for(http, task["taskId"])
        assert done["status"] == "completed" and done["result"]["isError"]
        assert done["result"]["structuredContent"]["status"] == "failed"
        assert "NOT_FOR_CLIENTS" not in str(done)
        rejected = await send(http, message="too many")
        assert rejected["isError"] and "rate limit" in rejected["content"][0]["text"]


@pytest.mark.parametrize("mode", ["shared", "http"])
async def test_native_files_and_follow_up(tmp_path, mode):
    async with (
        gateway(
            trace=tmp_path,
            file_mode=mode,
            file_dir=tmp_path,
            ssh_reverse="host",
            ssh_remote_port=18011,
            mcp_token="secret",
        ) as base,
        httpx.AsyncClient(
            base_url=base, trust_env=False, headers={"authorization": "Bearer secret"}
        ) as http,
    ):
        upload = await rpc(http, "tools/call", name="prepare_upload", arguments={"filename": "a"})
        item = upload["structuredContent"]
        assert (await http.put(item["upload_url"], content=b"test")).status_code == 201
        args = dict(message="file", files=[item["file"]], accept_files=True, request_id="id")
        task = await send(http, **args)
        done = await wait_for(http, task["taskId"])
        result = done["result"]["structuredContent"]
        ref = result["files"][0]["ref"]
        assert ref.startswith(base + "/files/")
        assert (await http.get(ref)).content == b"tset"
        forwarded = await rpc(
            http, "tasks/get", taskId=task["taskId"], headers={"host": "127.0.0.1:18011"}
        )
        remote_ref = forwarded["result"]["structuredContent"]["files"][0]["ref"]
        assert remote_ref == ref.replace(base, "http://127.0.0.1:18011")
        assert (await send(http, **args))["taskId"] == task["taskId"]
        assert len((tmp_path / "calls.log").read_text().splitlines()) == 1
        follow = await send(http, message="follow", context_id=result["context_id"])
        assert follow["taskId"] != task["taskId"]
        response = await wait_for(http, follow["taskId"])
        assert response["result"]["structuredContent"]["message"] == "2 unspecified follow"
