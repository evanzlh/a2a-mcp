"""Exercise the DSH ACP preset and the separately installable runtime on loopback."""

import json
import sys
from pathlib import Path

import pytest
from conftest import backend, serve
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route

from a2a_mcp.cli import parse_args
from a2a_mcp.limits import BridgeError


@pytest.fixture
async def local_model(tmp_path, monkeypatch):
    """Run the real runtime against a local Messages endpoint with no provider key."""
    pytest.importorskip("deepseek_harness_runtime")
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + ":/usr/bin:/bin")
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
            (
                "content_block_delta",
                dict(index=0, delta=dict(type="text_delta", text="[progress] Checking\nok")),
            ),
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
async def test_dsh_direct_acp(tmp_path, local_model, options, monkeypatch):
    requests, policies = local_model
    monkeypatch.delenv("DSH_HOME")
    cfg = parse_args(["dsh", "--cwd", str(tmp_path), *options])
    assert dict(cfg.agent.env)["DSH_HOME"] == str(cfg.state_dir / "dsh")
    async with backend(cfg) as bridge:
        context = None
        for prompt in ("acp-one", "acp-two"):
            task = await bridge.send(prompt, context_id=context)
            result = await bridge.get(task["task_id"], wait_seconds=20)
            assert result["status"] == "completed" and result["message"] == "ok", result
            context = result["context_id"]
    assert "acp-one" in str(requests[-1]) and "acp-two" in str(requests[-1])
    for prompt in requests:
        assert "delegated scope" in str(prompt) and "read-only" in str(prompt)
        assert "[progress] " in str(prompt)
    assert all("workspace-write" in policy for policy in policies)
    assert all("danger-full-access" not in policy for policy in policies)


async def test_dsh_prompt_fallback_and_strict_mode(tmp_path, local_model):
    requests, _ = local_model
    marker = "worker-policy-97d8"
    path = tmp_path / "worker.md"
    path.write_text(marker)
    args = ["dsh", "--cwd", str(tmp_path), "--system-prompt", str(path)]
    async with backend(parse_args(args)) as bridge:
        context = None
        for prompt in ("first", "second"):
            task = await bridge.send(prompt, context)
            result = await bridge.get(task["task_id"], 20)
            assert result["status"] == "completed", result
            assert result["system_prompt_delivery"] == "user_message"
            assert str(requests[-1][-1]).count(marker) == 1
            context = result["context_id"]
    async with backend(parse_args([*args, "--system-prompt-strict"])) as bridge:
        task = await bridge.send("must not reach the model")
        result = await bridge.get(task["task_id"], 20)
        assert result["status"] == "failed" and "systemPrompt" in result["message"]
    assert len(requests) == 2


async def test_dsh_recover_evicted_session_and_restart(tmp_path, local_model):
    requests, _ = local_model
    args = ["dsh", "--cwd", str(tmp_path), "--max-concurrent", "1"]

    async def ask(bridge, prompt, context=None):
        task = await bridge.send(prompt, context)
        result = await bridge.get(task["task_id"], 20)
        assert result["status"] == "completed" and result["message"] == "ok", result
        assert "session_warning" not in result
        return result["context_id"]

    async with backend(parse_args(args)) as bridge:
        original = await ask(bridge, "original-marker")
        await ask(bridge, "unrelated-marker")
        assert original == await ask(bridge, "followup-marker", original)
    async with backend(parse_args([*args, "--yolo"])) as elevated:
        with pytest.raises(BridgeError, match="expired"):
            await elevated.send("never", original)
    async with backend(parse_args(args)) as restarted:
        assert original == await ask(restarted, "after-restart-marker", original)
    assert len(requests) == 4
    assert "original-marker" not in str(requests[1])
    for history in requests[2:]:
        assert "original-marker" in str(history) and "followup-marker" in str(history)
        assert "unrelated-marker" not in str(history)
    assert "after-restart-marker" in str(requests[-1])
