import asyncio
import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import uvicorn

from a2a_mcp.bridge import Bridge
from a2a_mcp.config import Settings
from a2a_mcp.local import AcpAgent
from a2a_mcp.server import application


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


def worker(cwd):
    argv = (
        sys.executable,
        str(Path(__file__).with_name("acp_worker.py")),
        "--literal",
        "one argument",
    )
    return AcpAgent(cwd, argv, "Bridge Test")


@asynccontextmanager
async def backend(cfg):
    bridge = Bridge(cfg)
    try:
        yield bridge
    finally:
        await bridge.close()


@asynccontextmanager
async def gateway(*, trace=None, **kwargs):
    with TemporaryDirectory() as directory, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        kwargs.setdefault("description", "Answer test questions")
        cfg = Settings(worker(trace or Path(directory)), port=listener.getsockname()[1], **kwargs)
        async with application(cfg) as app, serve(app, listener) as base:
            yield base


@pytest.fixture(autouse=True)
def loopback_only(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("TEST_ACP_VARIANT", raising=False)
    monkeypatch.delenv("TEST_ACP_PROMPT_SUPPORT", raising=False)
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
