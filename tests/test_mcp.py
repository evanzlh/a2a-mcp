import asyncio
import json

import httpx
import pytest
from conftest import Agent, call, gateway
from mcp import Client


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_mcp_card_and_tasks(mode):
    agent = Agent()
    async with gateway(agent) as base, Client(base + "/mcp", mode=mode) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert set(tools) == {"get_agent_card", "send_message", "get_task", "cancel_task"}
        desc = tools["send_message"].description
        detail = "Details available only on the card."
        for name in ("get_agent_card", "send_message"):
            assert "Bridge Test — Answer test questions" in tools[name].description
        assert "get_agent_card" in desc and "wait_seconds" in desc
        assert not tools["get_agent_card"].input_schema["properties"]
        assert tools["get_agent_card"].annotations.read_only_hint
        assert tools["get_agent_card"].annotations.open_world_hint is False
        assert tools["get_task"].annotations.read_only_hint
        for name in ("send_message", "cancel_task"):
            assert not (tools[name].annotations and tools[name].annotations.read_only_hint)
        assert detail not in str(tools) and detail not in c.instructions
        result = await c.call_tool("get_agent_card", {})
        assert not result.is_error
        assert result.structured_content == {
            "name": "Bridge Test",
            "description": "Answer test questions",
            "instructions": f"## Details\n\n{detail}",
        }
        assert (
            result.content[0].text
            == f"# Bridge Test\n\nAnswer test questions\n\n## Details\n\n{detail}"
        )
        assert "internal.invalid" not in str(result) and "private-details" not in str(result)
        res = await call(c, "send_message", message="ask")
        task = res["task_id"]
        ask = await call(c, "get_task", task_id=task, wait_seconds=2)
        assert ask["status"] == "input_required"
        assert ask["message"] == "Which city?"
        reply = await call(c, "send_message", message="Shanghai", task_id=task)
        assert reply["task_id"] == task
        complete = await c.call_tool("get_task", {"task_id": task, "wait_seconds": 2})
        done = complete.structured_content
        assert done["artifacts"] and json.loads(complete.content[0].text) == done
        assert done["message"] == "Got Shanghai"
        new = await call(c, "send_message", message="more", context_id=done["context_id"])
        assert new["task_id"] != task
        assert done["context_id"] == new["context_id"]


async def test_concurrency_and_replay():
    agent = Agent(True)
    async with gateway(agent, max_concurrent=1) as base, Client(base + "/mcp") as c:

        async def submit():
            return await call(c, "send_message", message="hold", request_id="op1")

        a, b = await asyncio.gather(submit(), submit())
        assert a == b
        await asyncio.wait_for(agent.started.wait(), 2)
        assert agent.calls == ["hold"]
        for args in [dict(message="other", request_id="op1"), dict(message="other")]:
            assert (await c.call_tool("send_message", args)).is_error
        done = await call(c, "cancel_task", task_id=a["task_id"])
        assert done["status"] == "canceled"
        assert await submit() == a
        assert (await c.call_tool("get_task", {"task_id": "missing"})).is_error


async def test_auth():
    async with (
        gateway(Agent(), mcp_token="downstream-secret") as base,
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
        gateway(Agent(), task_timeout=0.25, rate_limit=1) as base,
        Client(base + "/mcp") as c,
    ):
        res = await call(c, "send_message", message="hold")
        denied = await c.call_tool("send_message", {"message": "new"})
        assert denied.is_error and "rate limit" in denied.content[0].text
        task = await call(c, "get_task", task_id=res["task_id"], wait_seconds=2)
        assert task["status"] == "canceled"
