import asyncio

import pytest
from a2a.types.a2a_pb2 import Part
from conftest import Agent, serve, upstream_app

from a2a_mcp.config import Settings
from a2a_mcp.upstream import connect, render


@pytest.mark.parametrize("streaming", [False, True])
async def test_lifecycle(streaming):
    agent = Agent(streaming)
    async with (
        serve(upstream_app(agent, auth_token="secret")) as url,
        connect(Settings(url, a2a_token="secret", poll_interval=0.02)) as client,
    ):
        assert client.card["name"] == "Bridge Test"
        assert client.streaming == streaming
        async with asyncio.timeout(2):
            reply = await client.send([Part(text="hold")], None, None, "unique")
            await agent.started.wait()
        assert render(reply)["status"] in {"submitted", "working"}
        assert render(await client.get(reply.id, 0.08))["status"] == "working"
        result = asyncio.create_task(client.get(reply.id, 2))
        await asyncio.sleep(0.08)
        agent.release.set()
        final = render(await result)
        assert final["message"] == "Got hold"
        assert final["status"] == "completed"
        assert final["context_id"] == reply.context_id
        assert final["artifacts"][0]["parts"][0]["text"] == "Got hold"
        assert agent.calls == ["hold"]


async def test_bad_upstream_token_is_not_an_unknown_submission():
    from a2a_mcp.bridge import Bridge
    from a2a_mcp.limits import BridgeError

    async with (
        serve(upstream_app(Agent(), auth_token="upstream-secret")) as url,
        connect(Settings(url, a2a_token="wrong")) as upstream,
    ):
        bridge = Bridge(upstream)
        with pytest.raises(BridgeError, match="A2A_AUTH_TOKEN"):
            await bridge.send("hello")
        await bridge.close()
