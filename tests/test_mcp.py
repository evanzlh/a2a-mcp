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
        assert "1800 seconds" in desc and "7200 seconds" in desc and "timeout_seconds" in desc
        assert not tools["get_agent_card"].input_schema["properties"]
        assert tools["get_agent_card"].annotations.read_only_hint
        assert tools["get_agent_card"].annotations.open_world_hint is False
        assert tools["get_task"].annotations.read_only_hint
        poll = tools["get_task"]
        assert "30 seconds or less" in poll.description and "user input" in poll.description
        wait = poll.input_schema["properties"]["wait_seconds"]
        assert (wait["minimum"], wait["default"], wait["maximum"]) == (0, 0, 300)
        assert "10–30 seconds" in wait["description"] and "unattended" in wait["description"]
        for name in ("send_message", "cancel_task"):
            assert not (tools[name].annotations and tools[name].annotations.read_only_hint)
        assert "task_id" not in tools["send_message"].input_schema["properties"]
        result = await c.call_tool("get_agent_card", {})
        assert not result.is_error
        assert result.structured_content == {
            "name": "Bridge Test",
            "description": "Answer test questions",
            "limits": {"default_task_timeout_seconds": 1800, "max_task_timeout_seconds": 7200},
        }
        assert result.content[0].text.startswith("# Bridge Test\n\nAnswer test questions\n\n")
        assert "timeout_seconds" in result.content[0].text
        res = await call(c, "send_message", message="city")
        assert res["timeout_seconds"] == 1800 and res["elapsed_seconds"] >= 0
        task = res["task_id"]
        complete = await c.call_tool("get_task", {"task_id": task, "wait_seconds": 3})
        done = complete.structured_content
        assert json.loads(complete.content[0].text) == done
        assert done["status"] == "completed" and done["message"] == "1 unspecified city"
        assert done["timeout_seconds"] == 1800 and done["elapsed_seconds"] >= res["elapsed_seconds"]
        assert "cancel_reason" not in done
        assert await call(c, "get_task", task_id=task, wait_seconds=300) == done
        assert (await c.call_tool("get_task", {"task_id": task, "wait_seconds": 301})).is_error
        assert await call(c, "cancel_task", task_id=task) == done
        new = await call(c, "send_message", message="more", context_id=done["context_id"])
        assert new["task_id"] != task
        assert done["context_id"] == new["context_id"]


async def test_worker_guidance_is_separate_from_the_task_and_public_card(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_ACP_VARIANT", "inspect-prompt")
    async with (
        gateway(trace=tmp_path, instructions="Public guide only") as base,
        Client(base + "/mcp") as c,
    ):
        context = None
        for message in ("Look up the current value.", "Save the requested summary."):
            task = await call(c, "send_message", message=message, context_id=context)
            done = await call(c, "get_task", task_id=task["task_id"], wait_seconds=3)
            assert done["status"] == "completed"
            original, guidance = json.loads((tmp_path / "prompt.json").read_text(encoding="utf-8"))
            assert original["text"] == message
            text = guidance["text"]
            assert "delegated scope" in text and "investigation depth" in text
            assert "read-only" in text and "only as required by the task" in text
            assert "directly and concisely" in text and "level of detail" in text
            assert text.count("[progress]") == 1 and "Public guide only" not in text
            context = task["context_id"]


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
        assert done["cancel_reason"] == "client_request" and "client" in done["message"]
        assert await call(c, "get_task", task_id=a["task_id"]) == done
        assert await call(c, "cancel_task", task_id=a["task_id"]) == done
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
        assert task["cancel_reason"] == "timeout" and "0.25 seconds" in task["message"]
        assert task["elapsed_seconds"] >= task["timeout_seconds"] == 0.25


@pytest.mark.parametrize("mode", ["off", "http", "shared"])
async def test_per_task_timeout_discovery_and_validation(tmp_path, mode):
    async with (
        gateway(
            file_mode=mode, file_dir=tmp_path, task_timeout=17, max_task_timeout=43, rate_limit=2
        ) as base,
        Client(base + "/mcp") as c,
    ):
        tools = {t.name: t for t in (await c.list_tools()).tools}
        send = tools["send_message"]
        assert "timeout_seconds" in tools["get_agent_card"].description
        assert "17 seconds" in send.description and "43 seconds" in send.description
        field = send.input_schema["properties"]["timeout_seconds"]
        assert field["default"] == 17 and field["maximum"] == 43
        assert field["exclusiveMinimum"] == 0 and field["type"] == "number"
        assert "timeout_seconds" not in send.input_schema["required"]
        assert (await call(c, "get_agent_card"))["limits"] == {
            "default_task_timeout_seconds": 17,
            "max_task_timeout_seconds": 43,
        }
        args = {"message": "first", "request_id": "one"}
        for bad in [0, -1, 43.01, True, "invalid", None]:
            res = await c.call_tool("send_message", {**args, "timeout_seconds": bad})
            assert res.is_error and "timeout_seconds" in res.content[0].text
            if bad == 43.01:
                assert "43" in res.content[0].text
        first = await call(c, "send_message", **args, timeout_seconds=43)
        assert first["timeout_seconds"] == 43
        assert first == await call(c, "send_message", **args, timeout_seconds=43.0)
        changed = await c.call_tool("send_message", {**args, "timeout_seconds": 42})
        assert changed.is_error and "request_id" in changed.content[0].text
        done = await call(c, "get_task", task_id=first["task_id"], wait_seconds=3)
        assert done["status"] == "completed" and done["timeout_seconds"] == 43
        followup = dict(message="second", context_id=first["context_id"], request_id="two")
        second = await call(c, "send_message", **followup)
        assert second["timeout_seconds"] == 17
        assert second == await call(c, "send_message", **followup, timeout_seconds=17)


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
