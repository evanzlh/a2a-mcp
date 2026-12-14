import asyncio
import socket
from contextlib import asynccontextmanager

import pytest
import uvicorn
from a2a_adapter import BaseA2AAdapter, InputRequired, to_a2a
from a2a_adapter.base_adapter import AdapterMetadata


@asynccontextmanager
async def serve(app, sock=None):
    """Serve real HTTP, including SSE, on an OS-assigned loopback port."""
    with sock or socket.socket() as listener:
        if not sock:
            listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                app, log_level="warning", ws="none", timeout_graceful_shutdown=2, access_log=False
            )
        )
        worker = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if worker.done():
                        await worker
                        raise RuntimeError("Server did not start")
                    await asyncio.sleep(0.005)
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            await worker


class Agent(BaseA2AAdapter):
    def __init__(self, streaming=False):
        self.streaming = streaming
        self.calls = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    def get_metadata(self):
        return AdapterMetadata(
            name="Bridge Test",
            description="Answer test questions",
            skills=[
                dict(
                    id="private-details",
                    name="Details",
                    tags=["test"],
                    description="Details available only on the card.",
                )
            ],
            streaming=self.streaming,
        )

    def supports_streaming(self):
        return self.streaming

    async def invoke(self, user_input, context_id=None, **kwargs):
        self.calls.append(user_input)
        self.started.set()
        if user_input.startswith("hold"):
            await self.release.wait()
        if user_input == "ask":
            return InputRequired("Which city?")
        return "Got " + user_input

    async def stream(self, user_input, context_id=None, **kwargs):
        yield await self.invoke(user_input, context_id, **kwargs)


def upstream_app(agent, **kwargs):
    # Deliberately advertise an internal-only host as happens with port forwarding.
    return to_a2a(agent, url="http://internal.invalid:7777/", **kwargs)


@asynccontextmanager
async def gateway(agent, **kwargs):
    from a2a_mcp.config import Settings
    from a2a_mcp.server import application

    async with serve(upstream_app(agent, auth_token="upstream-secret")) as url:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            cfg = Settings(
                url, port=port, a2a_token="upstream-secret", poll_interval=0.03, **kwargs
            )
            async with application(cfg) as app, serve(app, listener) as base:
                yield base


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch):
    # MCP's HTTP client otherwise inherits proxy routing even on some loopback setups.
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key.lower(), raising=False)
    for key in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(key, "localhost,127.0.0.1,::1")


async def call(client, name, **kwargs):
    result = await client.call_tool(name, kwargs)
    assert not result.is_error, result.content
    return result.structured_content
