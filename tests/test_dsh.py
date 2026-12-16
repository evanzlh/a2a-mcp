"""DeepSeek Harness configuration and optional offline runtime integration."""

import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import serve
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route

from a2a_mcp import adapters
from a2a_mcp.bridge import Bridge
from a2a_mcp.cli import parse_args
from a2a_mcp.limits import BridgeError
from a2a_mcp.upstream import connect


def test_dsh_extra_required(monkeypatch, capsys):
    monkeypatch.setattr("a2a_mcp.local.find_spec", lambda _: None)
    with pytest.raises(SystemExit):
        parse_args(["dsh"])
    assert "a2a-mcp[dsh]" in capsys.readouterr().err


@pytest.mark.parametrize(
    "options",
    [
        ["--", "--model", "raw"],
        ["--max-tokens", "0"],
        ["--startup-timeout", "-1"],
        ["--executable", "/no/such/file"],
    ],
)
def test_dsh_invalid_args(monkeypatch, options):
    monkeypatch.setattr("a2a_mcp.local.find_spec", lambda _: object())
    with pytest.raises(SystemExit):
        parse_args(["dsh", *options])


@pytest.mark.parametrize("mode", ["default", "yolo"])
async def test_sdk_configuration_and_child_secrets(tmp_path, monkeypatch, mode):
    monkeypatch.setattr("a2a_mcp.local.find_spec", lambda _: object())
    monkeypatch.setenv("MCP_AUTH_TOKEN", "private-a")
    monkeypatch.setenv("A2A_AUTH_TOKEN", "private-b")
    monkeypatch.setenv("DSH_PERMISSION_MODE", "workspace-write")
    cfg = parse_args(
        [
            "dsh",
            "--permission-mode",
            mode,
            "--cwd",
            str(tmp_path),
            "--profile",
            "custom",
            "--provider",
            "test",
            "--model",
            "my-model",
            "--reasoning-effort",
            "high",
            "--max-tokens",
            "400",
            "--dsh-home",
            str(tmp_path / "state"),
            "--startup-timeout",
            "25",
            "--task-timeout",
            "42",
            "--executable",
            sys.executable,
        ]
    )
    created = []
    make = adapters.local_adapter

    def capture(options):
        instance = make(options)
        created.append(instance)
        return instance

    def fake_harness(adapter):
        config = SimpleNamespace(env={"PROVIDER": "keep"})
        return SimpleNamespace(client=SimpleNamespace(config=config))

    monkeypatch.setattr(adapters, "local_adapter", capture)
    monkeypatch.setattr(adapters.DeepSeekHarnessAdapter, "_create_harness", fake_harness)
    async with connect(cfg):
        (driver,) = created
        assert driver.working_dir == str(tmp_path)
        assert driver.dsh_bin == sys.executable
        assert driver.dsh_home == str(tmp_path / "state")
        assert (
            driver.provider == "test" and driver.profile == "custom" and driver.model == "my-model"
        )
        assert (driver.max_tokens, driver.reasoning_effort) == (400, "high")
        assert (driver.timeout, driver.startup_timeout) == (42, 25)
        env = driver._create_harness().client.config.env
        expected = {"PROVIDER": "keep", "MCP_AUTH_TOKEN": "", "A2A_AUTH_TOKEN": ""}
        if mode == "yolo":
            expected["DSH_PERMISSION_MODE"] = "danger-full-access"
        assert env == expected
        assert os.environ["DSH_PERMISSION_MODE"] == "workspace-write"
        for context in ["test", "../unsafe", "x" * 200]:
            key = adapters.DeepSeekHarnessAdapter._session_key(context)
            assert driver._session_key(context) == (f"yolo-{key}" if mode == "yolo" else key)
    assert driver._closed


@pytest.fixture
async def local_model(tmp_path, monkeypatch):
    """Run the real SDK and child against a local Messages endpoint with no provider key."""
    pytest.importorskip("deepseek_harness")
    requests = []
    policies = []

    async def messages(request):
        body = await request.json()
        policies.append(str([body.get("system"), body["messages"]]))
        prompts = [m["content"] for m in body["messages"] if m["role"] == "user"]
        requests.append(prompts)
        message = dict(
            id="msg_test",
            type="message",
            role="assistant",
            model=body["model"],
            content=[],
            stop_reason=None,
            stop_sequence=None,
            usage=dict(input_tokens=10, output_tokens=0),
        )
        events = [
            ("message_start", dict(message=message)),
            ("content_block_start", dict(index=0, content_block=dict(type="text", text=""))),
            ("content_block_delta", dict(index=0, delta=dict(type="text_delta", text="ok"))),
            ("content_block_stop", dict(index=0)),
            (
                "message_delta",
                dict(
                    delta=dict(stop_reason="end_turn", stop_sequence=None),
                    usage=dict(output_tokens=1),
                ),
            ),
            ("message_stop", {}),
        ]
        sse = "".join(
            f"event: {t}\ndata: {json.dumps(dict(type=t, **data))}\n\n" for t, data in events
        )
        return Response(sse, media_type="text/event-stream")

    app = Starlette(routes=[Route("/v1/messages", messages, methods=["POST"])])
    monkeypatch.setenv("DEEPSEEK_API_KEY", "local-only")
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("DSH_PERMISSION_MODE", raising=False)
    monkeypatch.delenv("A2A_AUTH_TOKEN", raising=False)

    async with serve(app) as url:
        monkeypatch.setenv("DEEPSEEK_BASE_URL", url)
        yield requests, policies


@pytest.mark.parametrize("options", [[], ["--yolo"]])
async def test_dsh_direct_acp(tmp_path, local_model, options):
    requests, policies = local_model
    executable = Path(sys.executable).with_name("dsh")
    cfg = parse_args(
        ["--acp", str(executable), "--cwd", str(tmp_path), *options, "--", "--profile", "acp"]
    )
    async with connect(cfg) as backend:
        bridge = Bridge(backend)
        try:
            context = None
            for prompt in ("acp-one", "acp-two"):
                task = await bridge.send(prompt, context_id=context)
                result = await bridge.get(task["task_id"], wait_seconds=20)
                assert result["status"] == "completed" and result["message"] == "ok", result
                context = result["context_id"]
        finally:
            await bridge.close()
    assert "acp-one" in str(requests[-1]) and "acp-two" in str(requests[-1])
    # ACP permission responses must never implicitly disable the native sandbox.
    assert all("workspace-write" in policy for policy in policies)
    assert all("danger-full-access" not in policy for policy in policies)


async def test_dsh_direct_acp_resume_after_eviction(tmp_path, local_model):
    requests, _ = local_model
    executable = Path(sys.executable).with_name("dsh")
    cfg = parse_args(
        [
            "--acp",
            str(executable),
            "--cwd",
            str(tmp_path),
            "--max-concurrent",
            "1",
            "--",
            "--profile",
            "acp",
        ]
    )
    async with connect(cfg) as backend:
        bridge = Bridge(backend)
        try:
            context = None
            for message in ("original", "unrelated", "followup"):
                task = await bridge.send(
                    message, context_id=context if message == "followup" else None
                )
                result = await bridge.get(task["task_id"], wait_seconds=20)
                assert result["status"] == "completed" and result["message"] == "ok", result
                if message == "original":
                    context = task["context_id"]
        finally:
            await bridge.close()
    assert "original" in str(requests[-1]) and "unrelated" not in str(requests[-1])
    assert "followup" in str(requests[-1])

    # A fresh bridge has no trusted context-to-session mapping, even with the
    # same DSH_HOME. It must never silently replace history with a fresh chat.
    async with connect(cfg) as restarted:
        bridge = Bridge(restarted)
        try:
            with pytest.raises(BridgeError, match="expired"):
                await bridge.send("after restart", context_id=context)
        finally:
            await bridge.close()
    assert len(requests) == 3


async def test_dsh_bundled_runtime(tmp_path, local_model):
    requests, policies = local_model

    @asynccontextmanager
    async def runtime(*options):
        cfg = parse_args(
            [
                "dsh",
                "--cwd",
                str(tmp_path),
                "--poll-interval",
                "0.03",
                "--task-timeout",
                "20",
                *options,
            ]
        )
        assert not cfg.agent.command
        async with connect(cfg) as upstream:
            bridge = Bridge(upstream)

            async def ask(prompt, context=None):
                task = await bridge.send(prompt, context_id=context)
                result = await bridge.get(task["task_id"], wait_seconds=25)
                assert result["status"] == "completed" and result["message"] == "ok", result
                return task["context_id"]

            try:
                yield ask
            finally:
                await bridge.close()

    async with runtime() as ask:
        first = await ask("first-marker")
        assert first != await ask("second-marker")
        assert first == await ask("last-marker", first)
    # DSH persists permissions. Switch twice with the same state and context.
    async with runtime("--yolo") as ask:
        assert first == await ask("elevated-marker", first)
        assert first == await ask("elevated-followup", first)
    async with runtime("--permission-mode", "default") as ask:
        assert first == await ask("normal-again", first)
    assert len(requests) == 6
    assert "first-marker" not in str(requests[1])
    assert "first-marker" in str(requests[2]) and "second-marker" not in str(requests[2])
    assert "first-marker" not in str(requests[3])
    assert "elevated-marker" in str(requests[4])
    assert "first-marker" in str(requests[5]) and "elevated-marker" not in str(requests[5])
    for i, policy in enumerate(policies):
        assert ("danger-full-access" if i in (3, 4) else "workspace-write") in policy
