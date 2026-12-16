"""Small independent ACP v1 stdio peer for offline bridge tests."""

import json
import os
import subprocess
import sys
from pathlib import Path

SESSION = "local-session"
PRIVATE = "NOT_FOR_CLIENTS"


def write(**payload):
    print(json.dumps({"jsonrpc": "2.0", **payload}), flush=True)


def update(event, **payload):
    write(
        method="session/update",
        params={"sessionId": SESSION, "update": {"sessionUpdate": event, **payload}},
    )


def permission():
    options = [
        {"kind": key, "name": key, "optionId": f"id-{key}"}
        for key in ["allow_always", "allow_once", "reject_once"]
    ]
    if variant == "permanent":
        options = options[:1]
    write(
        id="permission",
        method="session/request_permission",
        params={"sessionId": SESSION, "toolCall": {"toolCallId": "op"}, "options": options},
    )
    outcome = json.loads(sys.stdin.readline())["result"]["outcome"]
    return outcome.get("optionId", outcome["outcome"])


def prompt(text):
    for method in ("auth/status_update", "quota/status_update"):
        write(method=method, params={"account": PRIVATE})
    update("agent_thought_chunk", content={"type": "text", "text": PRIVATE})
    update(
        "tool_call",
        toolCallId="op",
        title=PRIVATE,
        kind="read",
        status="in_progress",
        rawInput={"secret": PRIVATE},
    )
    if text == "child":
        # A helper outlives the stdio peer unless the bridge owns its process group.
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                "from pathlib import Path\nimport time\ntime.sleep(1)\nPath('survived').touch()",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    if text in ("child", "hold"):
        for line in sys.stdin:
            if json.loads(line).get("method") == "session/cancel":
                Path("canceled").touch()
                break
        return
    if text == "exit":
        sys.exit(7)
    if text == "large":
        text = "x" * (2 * 1024 * 1024)
    if text == "permission":
        text = permission()
    if text.startswith("file"):
        prefix = "Write intended output files directly into this directory: "
        raw = next(
            line.removeprefix("Input: ") for line in text.splitlines() if line.startswith("Input: ")
        )
        ref = json.loads(raw)["ref"]
        if ref.startswith("http://"):
            import httpx

            endpoint = next(
                line.removeprefix("Upload endpoint: ")
                for line in text.splitlines()
                if line.startswith("Upload endpoint: ")
            )
            with httpx.Client(trust_env=False) as client:
                data = client.get(ref).raise_for_status().content
                assert (
                    client.post(endpoint, files={"file": ("out.txt", data[::-1])}).status_code
                    == 201
                )
        else:
            output = next(
                line.removeprefix(prefix) for line in text.splitlines() if line.startswith(prefix)
            )
            data = Path(ref).read_bytes()
            (Path(output) / "out.txt").write_bytes(data[::-1])
        text = "published"
    update("tool_call_update", toolCallId="op", status="completed", rawOutput=PRIVATE)
    for chunk in [f"{turn} {mode} ", text]:
        update("agent_message_chunk", content={"type": "text", "text": chunk})


variant = os.environ.get("TEST_ACP_VARIANT")
mode = "unspecified"
turn = 0
for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    params = request.get("params", {})
    if method == "initialize":
        assert not os.getenv("MCP_AUTH_TOKEN") and not os.getenv("A2A_AUTH_TOKEN")
        assert sys.argv[1:] == ["--literal", "one argument"]
        assert params["protocolVersion"] == 1
        caps = {}
        if variant in ("load", "broken"):
            caps["loadSession"] = True
        if variant == "resume":
            caps["sessionCapabilities"] = {"resume": {}}
        result = {"protocolVersion": 2 if variant == "v2" else 1, "agentCapabilities": caps}
    elif method == "session/new":
        assert Path(params["cwd"]) == Path.cwd()
        if variant == "auth":
            write(id=request["id"], error={"code": -32000, "message": PRIVATE})
            continue
        result = {"sessionId": SESSION}
    elif method in ("session/load", "session/resume"):
        assert Path(params["cwd"]) == Path.cwd() and params["sessionId"] == SESSION
        if variant == "broken":
            write(id=request["id"], error={"code": -32602, "message": PRIVATE})
            continue
        assert method == f"session/{variant}"
        if variant == "load":
            update("agent_message_chunk", content={"type": "text", "text": PRIVATE})
        turn = 1
        result = {}
    elif method == "session/set_mode":
        mode = params["modeId"]
        if mode == "bad":
            write(id=request["id"], error={"code": -32602, "message": PRIVATE})
            continue
        result = {}
    elif method == "session/prompt":
        assert params["sessionId"] == SESSION
        turn += 1
        prompt(params["prompt"][0]["text"])
        reason = variant if variant in ("max_tokens", "refusal", "cancelled") else "end_turn"
        result = {"stopReason": reason}
    else:
        continue
    write(id=request["id"], result=result)
