"""Small independent ACP v1 stdio peer for offline bridge tests."""

import json
import os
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
    write(
        id="permission",
        method="session/request_permission",
        params={"sessionId": SESSION, "toolCall": {"toolCallId": "op"}, "options": options},
    )
    return json.loads(sys.stdin.readline())["result"]["outcome"]["optionId"]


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
    if text == "hold":
        for line in sys.stdin:
            if json.loads(line).get("method") == "session/cancel":
                Path("canceled").touch()
                break
        return
    if text == "exit":
        sys.exit(7)
    if text == "permission":
        text = permission()
    if text.startswith("file"):
        prefix = "Write intended output files directly into this directory: "
        output = next(
            line.removeprefix(prefix) for line in text.splitlines() if line.startswith(prefix)
        )
        raw = next(
            line.removeprefix("Input: ") for line in text.splitlines() if line.startswith("Input: ")
        )
        data = Path(json.loads(raw)["ref"]).read_bytes()
        (Path(output) / "out.txt").write_bytes(data[::-1])
        text = "published"
    update("tool_call_update", toolCallId="op", status="completed", rawOutput=PRIVATE)
    for chunk in [f"{turn} {mode} ", text]:
        update("agent_message_chunk", content={"type": "text", "text": chunk})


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
        result = {"protocolVersion": 1, "agentCapabilities": {}}
    elif method == "session/new":
        assert Path(params["cwd"]) == Path.cwd()
        result = {"sessionId": SESSION}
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
        result = {"stopReason": "end_turn"}
    else:
        continue
    write(id=request["id"], result=result)
