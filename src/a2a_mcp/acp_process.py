"""Give each local ACP worker a separate lifetime, including its CLI helpers."""

import asyncio
import os
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import acp

from .local import AcpAgent

_FRAME_LIMIT = 8 * 1024 * 1024


async def _stop_group(process: asyncio.subprocess.Process) -> None:
    # The peer may exit on EOF while a helper still owns an inherited pipe.
    # Never wait indefinitely for that pipe, or signal the bridge's own group.
    assert process.stdin is not None
    process.stdin.close()
    with suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), 0.5)
    try:
        os.killpg(process.pid, signal.SIGTERM)
        await asyncio.sleep(0.2)
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    with suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), 1)


@asynccontextmanager
async def worker_stdio(
    agent: AcpAgent,
) -> AsyncIterator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
    env = {k: v for k, v in os.environ.items() if k not in {"MCP_AUTH_TOKEN", "A2A_AUTH_TOKEN"}}
    env.update(agent.env)
    if os.name != "posix":
        async with acp.spawn_stdio_transport(
            *agent.command,
            cwd=agent.cwd,
            env=env,
            stderr=asyncio.subprocess.DEVNULL,
            limit=_FRAME_LIMIT,
        ) as (reader, writer, _):
            yield reader, writer
        return

    process = await asyncio.create_subprocess_exec(
        *agent.command,
        cwd=agent.cwd,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        limit=_FRAME_LIMIT,
        start_new_session=True,
    )
    try:
        assert process.stdout is not None and process.stdin is not None
        yield process.stdout, process.stdin
    finally:
        await _stop_group(process)
