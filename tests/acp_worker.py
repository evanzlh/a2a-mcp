"""Small independent ACP v1 stdio peer for offline bridge tests."""

import json
import os
import subprocess
import sys
import time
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
    if text in ("milestone", "plan-only"):
        update("agent_thought_chunk", content={"type": "text", "text": f"[progress] {PRIVATE}\n"})
        entries = [
            {"content": PRIVATE, "priority": "high", "status": "completed"},
            {"content": "Inspecting logs", "priority": "medium", "status": "in_progress"},
            {"content": PRIVATE, "priority": "low", "status": "pending"},
        ]
        update("plan", entries=entries)
        if text == "milestone":
            for chunk in ["[prog", "ress] Loaded\r", "\n[progress] 已发现", "三次重启\n"]:
                update("agent_message_chunk", content={"type": "text", "text": chunk})
            update("plan", entries=entries)
        update("agent_message_chunk", content={"type": "text", "text": "Final "})
        update("tool_call_update", toolCallId="op", status="completed", rawOutput=PRIVATE)
        for _ in range(1000):
            if Path("release").exists():
                break
            time.sleep(0.01)
        update("agent_message_chunk", content={"type": "text", "text": "answer"})
        return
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
    if text == "hold-report":
        update(
            "agent_message_chunk", content={"type": "text", "text": "[progress] Checking logs\n"}
        )
    if text in ("child", "hold", "hold-report"):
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
    if "<file_exchange>" in text:
        names = ["out.txt"] if text.startswith("file") else ["report.txt", "b.csv"]
        with open("calls.log", "a", encoding="utf-8") as log:
            print(json.dumps(text), file=log)
        if text.startswith("no files"):
            update("agent_message_chunk", content={"type": "text", "text": "done"})
            return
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
                for name in names:
                    assert (
                        client.post(endpoint, files={"file": (name, data[::-1])}).status_code == 201
                    )
        else:
            output = next(
                line.removeprefix(prefix) for line in text.splitlines() if line.startswith(prefix)
            )
            data = Path(ref).read_bytes()
            for name in names:
                (Path(output) / name).write_bytes(data[::-1])
            if len(names) > 1:
                (Path(output) / "bad").symlink_to(Path(ref))
        if len(names) > 1:
            update("agent_message_chunk", content={"type": "text", "text": "ready"})
            return
        text = "published"
    update("tool_call_update", toolCallId="op", status="completed", rawOutput=PRIVATE)
    for chunk in [f"{turn} {mode} ", text]:
        update("agent_message_chunk", content={"type": "text", "text": chunk})


variant = os.environ.get("TEST_ACP_VARIANT")
prompt_support = os.environ.get("TEST_ACP_PROMPT_SUPPORT")
mode = "unspecified"
turn = 0
for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    params = request.get("params", {})
    if prompt_support:
        with Path("requests.jsonl").open("a", encoding="utf-8") as events:
            print(json.dumps([method, params]), file=events)
    if method == "initialize":
        assert not os.getenv("MCP_AUTH_TOKEN") and not os.getenv("A2A_AUTH_TOKEN")
        assert sys.argv[1:] == ["--literal", "one argument"]
        assert params["protocolVersion"] == 1
        if variant == "no-init":
            continue
        caps = {}
        if variant in ("load", "broken"):
            caps["loadSession"] = True
        if variant == "resume":
            caps["sessionCapabilities"] = {"resume": {}}
        if prompt_support in ("native", "reject"):
            caps.setdefault("sessionCapabilities", {})["systemPrompt"] = {}
        result = {"protocolVersion": 2 if variant == "v2" else 1, "agentCapabilities": caps}
    elif prompt_support == "reject" and method in ("session/new", "session/load", "session/resume"):
        write(id=request["id"], error={"code": -32602, "message": str(params["systemPrompt"])})
        continue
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
        if variant == "inspect-prompt":
            Path("prompt.json").write_text(json.dumps(params["prompt"]), encoding="utf-8")
        assert "[progress] " in params["prompt"][1]["text"]
        turn += 1
        prompt(params["prompt"][0]["text"])
        reason = variant if variant in ("max_tokens", "refusal", "cancelled") else "end_turn"
        result = {"stopReason": reason}
    else:
        continue
    write(id=request["id"], result=result)
