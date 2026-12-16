"""Small offline ACP stdio peer used by smoke.py. Requires no model or login."""

import json
import sys
from pathlib import Path
from uuid import uuid4


def emit(**payload):
    print(json.dumps({"jsonrpc": "2.0", **payload}), flush=True)


def main():
    session = uuid4().hex
    city = None
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        method = request["method"]
        params = request["params"]
        if method == "initialize":
            result = {"protocolVersion": 1, "agentCapabilities": {}}
        elif method == "session/new":
            result = {"sessionId": session}
        elif method == "session/prompt" and params["sessionId"] == session:
            text = params["prompt"][0]["text"]
            message, _, instructions = text.partition("\n\n<file_exchange>\n")
            if city is None:
                city = message.strip()
                answer = "City saved."
            else:
                answer = f"Greetings from {city}!"
                prefix = "Write intended output files directly into this directory: "
                for entry in instructions.splitlines():
                    if entry.startswith(prefix):
                        output = Path(entry.removeprefix(prefix)).resolve()
                        # Restrict writes to the smoke test's dedicated exchange directory.
                        relative = output.relative_to(Path.cwd() / "files")
                        if relative.match("*/shared/*/output") and len(relative.parts) == 4:
                            with (output / "postcard.txt").open("x", encoding="utf-8") as f:
                                f.write(answer)
            emit(
                method="session/update",
                params={
                    "sessionId": session,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": answer},
                    },
                },
            )
            result = {"stopReason": "end_turn"}
        else:
            emit(id=request["id"], error={"code": -32601, "message": "Unsupported method"})
            continue
        emit(id=request["id"], result=result)


if __name__ == "__main__":
    main()
