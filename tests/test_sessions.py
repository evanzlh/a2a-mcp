"""Isolation, serialization and shutdown for single-session CLI backends."""

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from a2a_adapter import CancelledByAdapterError
from a2a_adapter.integrations.omp import OmpAdapter

from a2a_mcp import adapters
from a2a_mcp.bridge import Bridge
from a2a_mcp.cli import parse_args
from a2a_mcp.upstream import connect

PI_RPC = """
import json, sys
from pathlib import Path

session = sys.argv[sys.argv.index("--session-id") + 1]
folder = Path(sys.argv[sys.argv.index("--session-dir") + 1])
history = folder / "history"
for line in sys.stdin:
    req = json.loads(line)
    print(json.dumps({"type":"response", "id":req["id"], "success":True,
                      "data":{"sessionId":session}}), flush=True)
    if req["type"] == "prompt":
        prev = history.read_text() if history.exists() else ""
        answer = prev + req["message"]
        history.write_text(answer)
        print(json.dumps({"type":"message_update",
                          "assistantMessageEvent":{"type":"text_delta","delta":answer}}))
        print(json.dumps({"type":"agent_settled"}), flush=True)
"""


@pytest.mark.skipif(os.name != "posix", reason="POSIX executable test")
async def test_pi_rpc_reopens_only_the_requested_session(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("A2A_AUTH_TOKEN", raising=False)
    exe = tmp_path / "test-pi"
    exe.write_text("#!/usr/bin/env python3\n" + PI_RPC)
    exe.chmod(0o700)
    cfg = parse_args(
        ["pi", "--executable", str(exe), "--cwd", str(tmp_path), "--poll-interval", ".02"]
    )
    async with connect(cfg) as upstream:
        bridge = Bridge(upstream)

        async def turn(message, context_id=None):
            task = await bridge.send(message, context_id=context_id)
            result = await bridge.get(task["task_id"], wait_seconds=5)
            assert result["status"] == "completed", result
            return result

        try:
            first = await turn("first")
            other = await turn("other")
            assert other["message"] == "other" and other["context_id"] != first["context_id"]
            follow = await turn(" again", first["context_id"])
            assert follow["message"] == "first again"
        finally:
            await bridge.close()


@pytest.mark.parametrize("mode", ["default", "yolo"])
async def test_omp_approval_mode(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    cfg = parse_args(
        ["omp", "--cwd", str(tmp_path), "--executable", sys.executable, "--permission-mode", mode]
    )
    commands = []

    async def capture(worker, *args, **kwargs):
        commands.append(worker._create_rpc()._build_args(worker.session_dir))
        yield "ok"

    monkeypatch.setattr(OmpAdapter, "stream", capture)
    async with connect(cfg) as upstream:
        bridge = Bridge(upstream)
        try:
            task = await bridge.send("first")
            result = await bridge.get(task["task_id"], wait_seconds=5)
            assert result["status"] == "completed", result
        finally:
            await bridge.close()
    (command,) = commands
    if mode == "yolo":
        assert command[-2:] == ["--approval-mode", "yolo"]
    else:
        assert "--approval-mode" not in command


@pytest.mark.parametrize("kind", ["pi", "omp"])
async def test_context_queues_cancel_and_close(tmp_path, monkeypatch, kind):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    started = asyncio.Queue()
    closed = []

    class Worker:
        def __init__(self, options):
            self.directory = Path(options["session_dir"])
            self.release = asyncio.Event()

        async def stream(self, text, context_id, **kwargs):
            started.put_nowait((text, self.directory))
            await self.release.wait()
            yield text

        async def close(self):
            self.release.set()
            closed.append(self.directory)

        async def cancel(self, context_id, **kwargs):
            self.release.set()

    monkeypatch.setattr(adapters, "load_adapter", Worker)
    adapter = adapters.local_adapter({"adapter": kind, "working_dir": str(tmp_path)})

    def start(label, conversation):
        context = SimpleNamespace(task_id=label)
        return asyncio.create_task(adapter.invoke(label, conversation, context=context))

    async with asyncio.timeout(4):
        first = start("first", "../outside")
        _, directory = await started.get()
        assert directory.resolve().is_relative_to(adapter.root)
        queued = start("queued", "../outside")
        other = start("other", "different")
        name, second = await started.get()
        assert name == "other" and directory != second
        await adapter.cancel(context=SimpleNamespace(task_id="queued"))
        await adapter.cancel(context=SimpleNamespace(task_id="first"))
        await first
        with pytest.raises(CancelledByAdapterError):
            await queued
        assert not other.done()
        await adapter.close()
        await other
        assert started.empty() and set(closed) == {directory, second}
        assert not adapter.workers
