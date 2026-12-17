"""Opt-in tests with installed ACP binaries, temporary profiles and loopback models."""

import asyncio
import json
import os
import secrets
import shutil
import socket
import time
from contextlib import asynccontextmanager

import pytest
from conftest import backend, call, serve
from mcp import Client
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from a2a_mcp.cli import parse_args
from a2a_mcp.server import application

pytestmark = pytest.mark.skipif(
    os.environ.get("TEST_ACP_HARNESSES") != "1",
    reason="See docs/acp-validation.md for prerequisites",
)

PRESET = {"codex-acp": "codex", "claude-agent-acp": "claude", "pi-acp": "pi"}
MARKER = "fixture-84e7d1"


def sse(*events):
    chunks = []
    for event in events:
        if isinstance(event, dict) and "type" in event:
            chunks.append(f"event: {event['type']}\n")
        chunks.append(f"data: {json.dumps(event) if isinstance(event, dict) else event}\n\n")
    return Response("".join(chunks), media_type="text/event-stream")


def codex(body, result):
    """Responses API. Ignore auxiliary requests without the shell tool."""
    tools = [t.get("name") for t in body.get("tools", [])]
    if "exec_command" in tools and not result:
        note = dict(id="msg_0", type="message", role="assistant", phase="commentary", content=[])
        text = "[progress] Checking evidence\n"
        events = [
            dict(type="response.output_item.added", item=note, output_index=0),
            dict(
                type="response.output_text.delta",
                item_id="msg_0",
                output_index=0,
                content_index=0,
                delta=text,
            ),
            dict(
                type="response.output_item.done",
                output_index=0,
                item=dict(note, content=[dict(type="output_text", text=text)]),
            ),
        ]
        item = dict(
            id="fc_0",
            call_id="call_0",
            type="function_call",
            name="exec_command",
            arguments=json.dumps({"cmd": "cat evidence.txt", "login": False}),
        )
    else:
        item = dict(id="msg_1", type="message", role="assistant", content=[])
        events = [
            dict(type="response.output_item.added", item=item, output_index=0),
            dict(
                type="response.output_text.delta",
                item_id="msg_1",
                delta="Verified",
                output_index=0,
                content_index=0,
            ),
        ]
        item = dict(item, content=[dict(type="output_text", text="Verified")])
    rid = "resp_final" if result else "resp_start"
    return sse(
        dict(type="response.created", response=dict(id=rid, status="in_progress")),
        *events,
        dict(
            type="response.output_item.done",
            output_index=int(item["type"] == "function_call"),
            item=item,
        ),
        dict(
            type="response.completed",
            response=dict(
                id=rid,
                status="completed",
                usage={"input_tokens": 20, "output_tokens": 2, "total_tokens": 22},
            ),
        ),
    )


def pi(result):
    def chunk(delta, finish=None):
        return dict(
            id="cc1",
            object="chat.completion.chunk",
            created=int(time.time()),
            model="acp-test",
            choices=[dict(index=0, delta=delta, finish_reason=finish)],
        )

    read = dict(
        index=0,
        id="call_1",
        type="function",
        function=dict(name="read", arguments=json.dumps({"path": "evidence.txt"})),
    )
    payload = dict(content="Verified") if result else dict(tool_calls=[read])
    return sse(
        chunk(dict(role="assistant", **payload)),
        chunk({}, "stop" if result else "tool_calls"),
        "[DONE]",
    )


def claude(body, result):
    use = "Write" in [t.get("name") for t in body.get("tools", [])] and not result
    message = dict(
        id="msg_sample1",
        type="message",
        role="assistant",
        model=body["model"],
        content=[],
        stop_reason=None,
        stop_sequence=None,
        usage={"input_tokens": 32, "output_tokens": 1},
    )
    if use:
        block = dict(type="tool_use", id="toolu_sample", name="Write", input={})
        delta = dict(
            type="input_json_delta",
            partial_json=json.dumps(dict(file_path="sample.txt", content="test")),
        )
    else:
        block = dict(type="text", text="")
        delta = dict(type="text_delta", text="Verified")
    return sse(
        dict(type="message_start", message=message),
        dict(type="content_block_start", index=0, content_block=block),
        dict(type="content_block_delta", index=0, delta=delta),
        dict(type="content_block_stop", index=0),
        dict(
            type="message_delta",
            delta=dict(stop_reason="tool_use" if use else "end_turn", stop_sequence=None),
            usage={"output_tokens": 6},
        ),
        dict(type="message_stop"),
    )


def profile(monkeypatch, tmp_path, agent, url):
    # Use a clean environment even when the developer has a live provider configured.
    for key in list(os.environ):
        if key not in {"PATH", "LANG", "USER", "NO_PROXY", "no_proxy"}:
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("DISABLE_TELEMETRY", "1")
    if agent == "codex-acp":
        binary = shutil.which("codex")
        assert binary, "codex must be on PATH"
        monkeypatch.setenv("CODEX_PATH", binary)
        home = tmp_path / ".codex"
        monkeypatch.setenv("CODEX_HOME", str(home))
        home.mkdir()
        (home / "config.toml").write_text(f"""model="gpt-5.4"
model_provider="acp_test"
[model_providers.acp_test]
name="Loopback"
base_url="{url}/v1"
wire_api="responses"
request_max_retries=0
stream_max_retries=0
""")
    elif agent == "pi-acp":
        monkeypatch.setenv("PI_OFFLINE", "1")
        home = tmp_path / ".pi/agent"
        home.mkdir(parents=True)
        provider = dict(
            baseUrl=url + "/v1",
            api="openai-completions",
            apiKey="local",
            models=[{"id": "acp-test"}],
        )
        (home / "models.json").write_text(json.dumps({"providers": {"localcheck": provider}}))
        (home / "settings.json").write_text(
            json.dumps(dict(defaultProvider="localcheck", defaultModel="acp-test"))
        )
    elif agent == "codebuddy":
        monkeypatch.setenv("CODEBUDDY_API_KEY", "local-only")
        monkeypatch.setenv("CODEBUDDY_BASE_URL", url)
    elif agent == "claude-agent-acp":
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "local-only")
        monkeypatch.setenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
        monkeypatch.setenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")


@pytest.mark.parametrize(
    ("agent", "yolo"),
    [
        ("codex-acp", False),
        ("pi-acp", False),
        ("claude-agent-acp", False),
        ("claude-agent-acp", True),
    ],
)
async def test_harness_tool_roundtrip(tmp_path, monkeypatch, agent, yolo):
    # Hold the final model response until MCP has observed real tool progress.
    received = asyncio.Event()
    release = asyncio.Event()
    evidence = []

    async def model(request):
        if request.method == "GET":
            return JSONResponse(
                {
                    "object": "list",
                    "data": [{"id": "gpt-5.4", "object": "model", "owned_by": "local"}],
                }
            )
        body = await request.json()
        result = False
        if agent == "codex-acp":
            result = any(
                isinstance(i, dict) and i.get("type") == "function_call_output"
                for i in body.get("input", [])
            )
        elif agent == "pi-acp":
            result = any(m.get("role") == "tool" for m in body.get("messages", []))
        else:
            result = '"tool_result"' in json.dumps(body)
        if result:
            evidence.append(body)
            received.set()
            await asyncio.wait_for(release.wait(), 10)
        if agent == "codex-acp":
            return codex(body, result)
        if agent == "pi-acp":
            return pi(result)
        return claude(body, result)

    work = tmp_path / "work"
    work.mkdir()
    (work / "evidence.txt").write_text(MARKER)
    stub = Starlette(routes=[Route("/{path:path}", model, methods=["GET", "POST"])])
    async with serve(stub) as url:
        profile(monkeypatch, tmp_path, agent, url)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            args = [PRESET[agent], "--port", str(sock.getsockname()[1]), "--cwd", str(work)]
            if agent == "claude-agent-acp":
                args += ["--acp-mode", "default"]
            if yolo:
                args.append("--yolo")
            async with (
                application(parse_args(args)) as app,
                serve(app, sock) as base,
                Client(base + "/mcp") as client,
            ):
                task = await call(client, "send_message", message="Verify provided fixture only")
                assert task["status"] == "working"
                try:
                    async with asyncio.timeout(30):
                        while not received.is_set():
                            status = await call(client, "get_task", task_id=task["task_id"])
                            assert status["status"] == "working", status
                            await asyncio.sleep(0.1)
                    progress = await call(client, "get_task", task_id=task["task_id"])
                    assert "Tools started: 1." in progress["message"]
                    assert MARKER not in str(progress) and "sample.txt" not in str(progress)
                    if agent == "codex-acp":
                        worker_input = str(evidence[0]["input"])
                        assert "delegated scope" in worker_input and "read-only" in worker_input
                        assert "For long tasks, report" in worker_input
                        assert progress["progress"]["text"] == "Checking evidence"
                finally:
                    release.set()
                final = await call(client, "get_task", task_id=task["task_id"], wait_seconds=15)
                assert final["status"] == "completed" and "Verified" in final["message"], final
                assert "[progress]" not in final["message"] and "progress" not in final
                if agent == "claude-agent-acp":
                    output = work / "sample.txt"
                    assert final.get("permission_denied", False) == (not yolo)
                    if yolo:
                        assert output.read_text() == "test"
                    else:
                        assert not output.exists() and "refused permission" in str(evidence)
                else:
                    assert MARKER in str(evidence)


@asynccontextmanager
async def local_gateway(tmp_path, work, provider, monkeypatch):
    # The OpenClaw ACP command is a gateway client. Keep the entire gateway local.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    root = tmp_path / ".openclaw"
    root.mkdir(mode=0o700)
    token = secrets.token_hex(32)
    (root / "token").write_text(token)
    config = dict(
        gateway=dict(mode="local"),
        agents=dict(defaults=dict(model=dict(primary="localcheck/acp-test"), workspace=str(work))),
        models=dict(providers=dict(localcheck=provider)),
    )
    (root / "openclaw.json").write_text(json.dumps(config))
    monkeypatch.setenv("OPENCLAW_GATEWAY_TOKEN", token)
    monkeypatch.setenv("OPENCLAW_SKIP_CHANNELS", "1")
    monkeypatch.setenv("OPENCLAW_SKIP_CRON", "1")
    gateway = await asyncio.create_subprocess_exec(
        "openclaw",
        "gateway",
        "run",
        "--bind",
        "loopback",
        "--port",
        str(port),
        "--auth",
        "token",
        cwd=work,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(30):
            while gateway.returncode is None:
                try:
                    _, writer = await asyncio.open_connection("127.0.0.1", port)
                except OSError:
                    await asyncio.sleep(0.1)
                else:
                    writer.close()
                    await writer.wait_closed()
                    break
            else:
                pytest.fail("OpenClaw Gateway exited before binding")
        yield ["--url", f"ws://127.0.0.1:{port}", "--token-file", str(root / "token")]
    finally:
        if gateway.returncode is None:
            gateway.terminate()
            try:
                await asyncio.wait_for(gateway.wait(), 10)
            except TimeoutError:
                gateway.kill()
                await gateway.wait()


@asynccontextmanager
async def session_args(agent, tmp_path, work, url, monkeypatch):
    profile(monkeypatch, tmp_path, agent, url)
    provider = dict(
        baseUrl=url + "/v1",
        api="openai-completions",
        apiKey="local",
        models=[dict(id="acp-test", name="check", contextWindow=128000, maxTokens=8192)],
    )
    if agent == "openclaw":
        async with local_gateway(tmp_path, work, provider, monkeypatch) as args:
            yield args
    elif agent == "omp":
        monkeypatch.setenv("PI_OFFLINE", "1")
        root = tmp_path / ".omp" / "agent"
        root.mkdir(parents=True)
        (root / "models.yml").write_text(json.dumps(dict(providers=dict(localcheck=provider))))
        yield ["--model", "localcheck/acp-test"]
    else:
        yield []


@pytest.mark.parametrize(
    "agent", ["codex-acp", "pi-acp", "claude-agent-acp", "omp", "codebuddy", "openclaw"]
)
async def test_harness_history_after_eviction(tmp_path, monkeypatch, agent):
    turns = ("ctx-first-738", "ctx-second-346", "unrelated-421", "follow-234")
    history = []
    prompt_marker = "worker-policy-97d8"
    prompt_roles = []

    async def model(request):
        if request.method == "GET":
            return JSONResponse(
                {
                    "object": "list",
                    "data": [{"id": "acp-test", "object": "model", "owned_by": "local"}],
                }
            )
        body = await request.json()
        history.append({tag for tag in turns if tag in json.dumps(body)})
        if agent == "codex-acp":
            # Codex also sends auxiliary requests without the main session's tools.
            if any(t.get("name") == "exec_command" for t in body.get("tools", [])):
                prompt_roles.append(
                    [i.get("role") for i in body["input"] if prompt_marker in str(i)]
                )
            return codex(body, True)
        if agent == "claude-agent-acp":
            return claude(body, True)
        return pi(True)

    work = tmp_path / "work"
    work.mkdir()
    stub = Starlette(routes=[Route("/{path:path}", model, methods=["GET", "POST"])])
    async with serve(stub) as url, session_args(agent, tmp_path, work, url, monkeypatch) as args:
        flags = [PRESET.get(agent, agent), "--cwd", str(work), "--max-concurrent", "1"]
        if agent == "codex-acp":
            path = tmp_path / "worker.md"
            path.write_text(prompt_marker)
            flags += ["--system-prompt", str(path), "--system-prompt-strict"]
        cfg = parse_args([*flags, "--", *args])
        async with backend(cfg) as bridge:
            context = None
            for i, prompt in enumerate(turns):
                history.clear()
                task = await bridge.send(prompt, None if i == 2 else context)
                context = context or task["context_id"]
                result = await bridge.get(task["task_id"], 40)
                assert result["status"] == "completed" and "Verified" in result["message"], result
                expected = set(turns[: i + 1]) - {turns[2]} if i != 2 else {turns[2]}
                assert expected in history, history
                assert all(turns[2] not in h or len(h) == 1 for h in history)
        # Reopen the same instance from disk, with no live worker or in-memory ID map.
        history.clear()
        async with backend(cfg) as restarted:
            task = await restarted.send("after restart", context)
            result = await restarted.get(task["task_id"], 40)
            assert result["status"] == "completed" and "Verified" in result["message"], result
            assert result["context_id"] == context
            assert {turns[0], turns[1], turns[3]} in history, history
            assert all(turns[2] not in h for h in history)
            if agent == "codex-acp":
                assert result["system_prompt_delivery"] == "acp_append"
                assert len(prompt_roles) >= 5
                assert all(roles == ["developer"] for roles in prompt_roles), prompt_roles
