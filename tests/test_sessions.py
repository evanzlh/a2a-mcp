"""Checkpoint isolation, expiry and failure handling with an independent ACP process."""

import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest
from conftest import backend, worker

from a2a_mcp.config import Settings
from a2a_mcp.limits import BridgeError


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_ACP_VARIANT", "load")
    return Settings(worker(tmp_path), state_dir=tmp_path / "private", mcp_token="private-token")


async def completed(bridge, message, context=None):
    sent = await bridge.send(message, context_id=context)
    answer = await bridge.get(sent["task_id"], 5)
    assert answer["status"] == "completed", answer
    return answer


async def test_restart_isolation(cfg, tmp_path):
    async with backend(cfg) as bridge:
        first = await completed(bridge, "do not persist this prompt")
        path = bridge.backend.store.path
        assert b"private-token" not in path.read_bytes()
        assert b"do not persist this prompt" not in path.read_bytes()
        assert "private-token" not in str(path)
    ctx = first["context_id"]
    for other in (
        replace(cfg, port=5544),
        replace(cfg, mcp_token="another"),
        replace(cfg, state_dir=tmp_path / "other"),
        replace(cfg, agent=replace(cfg.agent, permission_mode="yolo")),
        replace(cfg, agent=replace(cfg.agent, mode="review")),
        replace(cfg, agent=replace(cfg.agent, cwd=tmp_path.parent)),
        replace(cfg, agent=replace(cfg.agent, command=(*cfg.agent.command, "--extra"))),
    ):
        async with backend(other) as restarted:
            with pytest.raises(BridgeError, match="expired"):
                await restarted.send("no", ctx)
    async with backend(cfg) as restarted:
        with pytest.raises(BridgeError, match="expired"):
            await restarted.get(first["task_id"])
        for unknown in ["local-session", "../arbitrary", "' OR 1=1 --"]:
            with pytest.raises(BridgeError, match="expired"):
                await restarted.send("no", unknown)
        answer = await completed(restarted, "continued", ctx)
        assert answer["context_id"] == ctx and answer["message"] == "2 unspecified continued"


async def test_expiry_across_restart(cfg, monkeypatch):
    # The database stores wall time, whereas asyncio.sleep uses a monotonic clock.
    now = 1_700_000_000.0
    monkeypatch.setattr("a2a_mcp.sessions.time", SimpleNamespace(time=lambda: now))
    cfg = replace(cfg, request_ttl=1)
    async with backend(cfg) as bridge:
        ctx = (await completed(bridge, "one"))["context_id"]
    now += 0.75
    async with backend(cfg) as restarted:
        assert restarted.backend.store.lookup(ctx) == "local-session"
    now += 0.25
    async with backend(cfg) as restarted:
        with pytest.raises(BridgeError, match="expired"):
            await restarted.send("no", ctx)


async def test_canceled_followup_cannot_reload_stale_checkpoint(cfg):
    async with backend(cfg) as bridge:
        ctx = (await completed(bridge, "one"))["context_id"]
        followup = await bridge.send("hold", ctx)
        await bridge.cancel(followup["task_id"])
    async with backend(cfg) as restarted:
        with pytest.raises(BridgeError, match="expired"):
            await restarted.send("no", ctx)


async def test_checkpoint_write_failure_preserves_completed_reply(cfg, monkeypatch):
    def fail(*args):
        raise sqlite3.OperationalError("private path")

    async with backend(cfg) as bridge:
        monkeypatch.setattr(bridge.backend.store, "save", fail)
        result = await completed(bridge, "ok")
        assert result["message"] == "1 unspecified ok" and result["session_warning"]
        assert "private path" not in str(result)


async def test_restore_failure_before_dispatch_keeps_checkpoint(cfg, monkeypatch):
    async with backend(cfg) as bridge:
        ctx = (await completed(bridge, "one"))["context_id"]
    monkeypatch.setenv("TEST_ACP_VARIANT", "broken")
    async with backend(cfg) as broken:
        failed = await broken.send("must-not-execute", ctx)
        assert (await broken.get(failed["task_id"], 5))["status"] == "failed"
    monkeypatch.setenv("TEST_ACP_VARIANT", "load")
    async with backend(cfg) as restarted:
        answer = await completed(restarted, "try again", ctx)
        assert answer["message"] == "2 unspecified try again"
