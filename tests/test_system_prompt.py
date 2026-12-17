"""Exercise system prompt delivery over a real ACP subprocess and MCP transport."""

import json
import sys
from dataclasses import replace

import pytest
from conftest import backend, call, gateway, worker
from mcp import Client

from a2a_mcp.cli import parse_args
from a2a_mcp.config import Settings
from a2a_mcp.limits import BridgeError

PROMPT = "# Worker\n只复核数字。\nprivate-worker-marker"


def requests(root):
    lines = (root / "requests.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def test_operator_prompt_snapshot_and_namespace(tmp_path, capsys):
    args = ["--acp", sys.executable]
    with pytest.raises(SystemExit):
        parse_args([*args, "--system-prompt-strict"])
    assert "requires --system-prompt" in capsys.readouterr().err
    path = tmp_path / "worker.md"
    path.write_text(PROMPT, encoding="utf-8-sig")
    cfg = parse_args([*args, "--system-prompt", str(path)])
    path.write_text("new prompt")
    assert cfg.system_prompt == PROMPT
    assert "private-worker-marker" not in repr(cfg)
    assert cfg.namespace == replace(cfg, instructions="public description").namespace
    assert (
        len(
            {
                cfg.namespace,
                parse_args(args).namespace,
                parse_args([*args, "--system-prompt", str(path)]).namespace,
                replace(cfg, system_prompt_strict=True).namespace,
            }
        )
        == 4
    )


@pytest.mark.parametrize("support", ["native", "absent"])
@pytest.mark.parametrize("restore", ["resume", "load"])
async def test_delivery_per_session_and_turn(tmp_path, monkeypatch, caplog, support, restore):
    monkeypatch.setenv("TEST_ACP_VARIANT", restore)
    monkeypatch.setenv("TEST_ACP_PROMPT_SUPPORT", support)
    cfg = Settings(worker(tmp_path), system_prompt=PROMPT)
    native = support == "native"
    context = None
    for turns in (["first", "second"], ["after restart"]):
        async with backend(cfg) as bridge:
            for message in turns:
                sent = await bridge.send(message, context)
                context = sent["context_id"]
                done = await bridge.get(sent["task_id"], 5)
                assert done["status"] == "completed"
                assert done["system_prompt_delivery"] == (
                    "acp_append" if native else "user_message"
                )
                assert "private-worker-marker" not in str(done)
            assert b"private-worker-marker" not in bridge.backend.store.path.read_bytes()
    frames = requests(tmp_path)
    sessions = [(m, p) for m, p in frames if m in ("session/new", "session/load", "session/resume")]
    assert [m for m, _ in sessions] == ["session/new", f"session/{restore}"]
    for _, params in sessions:
        if native:
            assert params["systemPrompt"] == {
                "mode": "append",
                "content": [{"type": "text", "text": PROMPT}],
            }
        else:
            assert "systemPrompt" not in params
    prompts = [p["prompt"] for m, p in frames if m == "session/prompt"]
    assert [p[0]["text"] for p in prompts] == ["first", "second", "after restart"]
    for _, guidance in prompts:
        assert guidance["text"].count(PROMPT) == (0 if native else 1)
        assert guidance["text"].count("[progress]") == 1
    assert ("Falling back" in caplog.text) == (not native)
    assert "private-worker-marker" not in caplog.text


@pytest.mark.parametrize("support,strict", [("absent", True), ("reject", False), ("reject", True)])
async def test_failed_negotiation_never_dispatches_or_retries(
    tmp_path, monkeypatch, caplog, support, strict
):
    monkeypatch.setenv("TEST_ACP_PROMPT_SUPPORT", support)
    cfg = Settings(worker(tmp_path), system_prompt=PROMPT, system_prompt_strict=strict)
    async with backend(cfg) as bridge:
        task = await bridge.send("never run")
        done = await bridge.get(task["task_id"], 5)
        assert done["status"] == "failed" and "system" in done["message"]
        assert "system_prompt_delivery" not in done
        assert "private-worker-marker" not in str(done) + caplog.text
    methods = [m for m, _ in requests(tmp_path)]
    assert "session/prompt" not in methods
    assert methods.count("session/new") == (1 if support == "reject" else 0)


@pytest.mark.parametrize("restore", ["resume", "load"])
async def test_rejected_restore_keeps_checkpoint(tmp_path, monkeypatch, restore):
    monkeypatch.setenv("TEST_ACP_VARIANT", restore)
    cfg = Settings(worker(tmp_path), system_prompt=PROMPT)
    context = None
    for support, message in [("native", "first"), ("reject", "blocked"), ("native", "retry")]:
        monkeypatch.setenv("TEST_ACP_PROMPT_SUPPORT", support)
        async with backend(cfg) as bridge:
            task = await bridge.send(message, context)
            context = context or task["context_id"]
            done = await bridge.get(task["task_id"], 5)
            assert done["context_id"] == context
            if support == "reject":
                assert done["status"] == "failed" and "system prompt" in done["message"]
            else:
                assert done["status"] == "completed"
                assert done["system_prompt_delivery"] == "acp_append"
    frames = requests(tmp_path)
    assert [m for m, _ in frames].count(f"session/{restore}") == 2
    assert [p["prompt"][0]["text"] for m, p in frames if m == "session/prompt"] == [
        "first",
        "retry",
    ]


@pytest.mark.parametrize("configured", [False, True])
async def test_worker_prompt_is_private_and_server_controlled(tmp_path, monkeypatch, configured):
    monkeypatch.setenv("TEST_ACP_PROMPT_SUPPORT", "native")
    async with (
        gateway(
            trace=tmp_path,
            instructions="Public card",
            system_prompt=PROMPT if configured else None,
            system_prompt_strict=configured,
        ) as base,
        Client(base + "/mcp") as client,
    ):
        tools = await client.list_tools()
        card = await client.call_tool("get_agent_card", {})
        assert card.structured_content["instructions"] == "Public card"
        assert "private-worker-marker" not in str(tools) + client.instructions + str(card)
        bad = await client.call_tool("send_message", {"message": "no", "system_prompt": "override"})
        assert bad.is_error
        task = await call(client, "send_message", message="ok")
        done = await call(client, "get_task", task_id=task["task_id"], wait_seconds=5)
        assert done["status"] == "completed"
        assert ("system_prompt_delivery" in done) == configured
        if configured:
            assert done["system_prompt_delivery"] == "acp_append"
    frames = requests(tmp_path)
    assert "Public card" not in str(frames)
    assert str(frames).count("private-worker-marker") == int(configured)
    assert sum(m == "session/prompt" for m, _ in frames) == 1
    if not configured:
        assert all("systemPrompt" not in p for _, p in frames)


async def test_changed_prompt_cannot_resume_another_role(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_ACP_VARIANT", "resume")
    cfg = Settings(worker(tmp_path), system_prompt=PROMPT)
    async with backend(cfg) as bridge:
        first = await bridge.send("one")
        assert (await bridge.get(first["task_id"], 5))["status"] == "completed"
    for other in (
        replace(cfg, system_prompt="Other role"),
        replace(cfg, system_prompt=None),
        replace(cfg, system_prompt_strict=True),
    ):
        async with backend(other) as bridge:
            with pytest.raises(BridgeError, match="expired"):
                await bridge.send("two", first["context_id"])
