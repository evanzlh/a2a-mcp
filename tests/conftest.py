import asyncio
import socket
from contextlib import asynccontextmanager

import uvicorn
from a2a_adapter import BaseA2AAdapter, InputRequired, to_a2a
from a2a_adapter.base_adapter import AdapterMetadata


@asynccontextmanager
async def serve(app):
    """Serve real HTTP, including SSE, on an OS-assigned loopback port."""
    with socket.socket() as listener:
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
