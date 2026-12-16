import asyncio
import json

import httpx
import pytest
from conftest import call, gateway
from mcp import Client


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_mcp_card_and_tasks(mode):
    async with gateway() as base, Client(base + "/mcp", mode=mode) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert set(tools) == {"get_agent_card", "send_message", "get_task", "cancel_task"}
        desc = tools["send_message"].description
        for name in ("get_agent_card", "send_message"):
            assert "Bridge Test — Answer test questions" in tools[name].description
        assert "get_agent_card" in desc and "wait_seconds" in desc
        assert not tools["get_agent_card"].input_schema["properties"]
        assert tools["get_agent_card"].annotations.read_only_hint
        assert tools["get_agent_card"].annotations.open_world_hint is False
        assert tools["get_task"].annotations.read_only_hint
        for name in ("send_message", "cancel_task"):
            assert not (tools[name].annotations and tools[name].annotations.read_only_hint)
        assert "task_id" not in tools["send_message"].input_schema["properties"]
        result = await c.call_tool("get_agent_card", {})
        assert not result.is_error
        assert result.structured_content == {
            "name": "Bridge Test",
            "description": "Answer test questions",
        }
        assert result.content[0].text == "# Bridge Test\n\nAnswer test questions"
        res = await call(c, "send_message", message="city")
        task = res["task_id"]
        complete = await c.call_tool("get_task", {"task_id": task, "wait_seconds": 3})
        done = complete.structured_content
        assert json.loads(complete.content[0].text) == done
        assert done["status"] == "completed" and done["message"] == "1 unspecified city"
        new = await call(c, "send_message", message="more", context_id=done["context_id"])
        assert new["task_id"] != task
        assert done["context_id"] == new["context_id"]


async def test_concurrency_and_replay():
    async with gateway(max_concurrent=1) as base, Client(base + "/mcp") as c:

        async def submit():
            return await call(c, "send_message", message="hold", request_id="op1")

        a, b = await asyncio.gather(submit(), submit())
        assert a == b
        for args in [dict(message="other", request_id="op1"), dict(message="other")]:
            assert (await c.call_tool("send_message", args)).is_error
        done = await call(c, "cancel_task", task_id=a["task_id"])
        assert done["status"] == "canceled"
        assert await submit() == a
        assert (await c.call_tool("get_task", {"task_id": "missing"})).is_error


async def test_auth():
    async with (
        gateway(mcp_token="downstream-secret") as base,
        httpx.AsyncClient(trust_env=False) as http,
    ):
        url = base + "/mcp"
        assert (await http.post(url)).status_code == 401
        assert (
            await http.post(url, headers={"Authorization": "Bearer upstream-secret"})
        ).status_code == 401
        headers = {
            "Authorization": "Bearer downstream-secret",
            "accept": "application/json, text/event-stream",
        }
        req = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        assert (
            await http.post(url, headers={**headers, "origin": "http://invalid"}, json=req)
        ).status_code == 403
        assert (
            await http.post(url, headers={**headers, "host": "invalid"}, json=req)
        ).status_code == 421
        assert (await http.post(url, headers=headers, json=req)).status_code == 200


async def test_deadline_and_rate():
    async with (
        gateway(task_timeout=0.25, rate_limit=1) as base,
        Client(base + "/mcp") as c,
    ):
        res = await call(c, "send_message", message="hold")
        denied = await c.call_tool("send_message", {"message": "new"})
        assert denied.is_error and "rate limit" in denied.content[0].text
        task = await call(c, "get_task", task_id=res["task_id"], wait_seconds=2)
        assert task["status"] == "canceled"


@pytest.mark.parametrize("mode", ["off", "http"])
async def test_unrecognized_arguments_never_dispatch_a_prompt(mode):
    async with gateway(file_mode=mode, rate_limit=1) as base, Client(base + "/mcp") as client:
        extras = [{"task_id": "legacy-id"}, {"contextId": "misspelled"}, {"context_id": "null"}]
        if mode == "off":
            extras.extend([{"files": []}, {"accept_files": True}])
        for extra in extras:
            result = await client.call_tool("send_message", {"message": "do not run", **extra})
            assert result.is_error, extra
        sent = await call(client, "send_message", message="run this one")
        assert sent["status"] == "working"
        for tool in (await client.list_tools()).tools:
            assert tool.input_schema["additionalProperties"] is False


@pytest.mark.parametrize(
    ("host", "port", "public_url", "origin"),
    [
        ("127.0.0.1", 80, None, "http://127.0.0.1"),
        ("::1", 80, None, "http://[::1]"),
        ("127.0.0.1", 9000, "https://Proxy.Example.org:443/prefix", "https://proxy.example.org"),
        ("127.0.0.1", 9000, "https://proxy.example.org", "https://Proxy.Example.org:443"),
    ],
)
async def test_default_ports_and_host_case(tmp_path, host, port, public_url, origin):
    from conftest import worker

    from a2a_mcp.config import Settings
    from a2a_mcp.server import application

    cfg = Settings(
        worker(tmp_path), host=host, port=port, public_url=public_url, mcp_token="client"
    )
    async with (
        application(cfg) as app,
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as http,
    ):
        headers = {"accept": "application/json, text/event-stream", "origin": origin}
        req = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        assert (await http.post("/mcp", headers=headers, json=req)).status_code == 401
        headers["authorization"] = "Bearer client"
        assert (await http.post("/mcp", headers=headers, json=req)).status_code == 200
        headers["origin"] = "https://proxy.example.org:8443"
        assert (await http.post("/mcp", headers=headers, json=req)).status_code == 403
        headers["host"] = "proxy.example.org:8443"
        assert (await http.post("/mcp", headers=headers, json=req)).status_code == 421
