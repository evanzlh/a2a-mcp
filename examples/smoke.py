"""Start an offline ACP peer and the CLI, exercise the MCP client, then tear both down."""

import argparse
import asyncio
import os
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import httpx
from mcp import Client


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def process(*command):
    env = {k: v for k, v in os.environ.items() if k not in {"MCP_AUTH_TOKEN", "A2A_AUTH_TOKEN"}}
    env["no_proxy"] = env["NO_PROXY"] = "localhost,127.0.0.1"
    with subprocess.Popen(command, env=env) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()


async def ready(proc, port):
    async with asyncio.timeout(15):
        while proc.poll() is None:
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
            except OSError:
                await asyncio.sleep(0.05)
            else:
                writer.close()
                await writer.wait_closed()
                return
        raise RuntimeError(f"Server exited with code {proc.returncode}")


async def check(port):
    async with Client(f"http://127.0.0.1:{port}/mcp") as client:

        async def call(tool, **params):
            result = await client.call_tool(tool, params)
            if result.is_error:
                raise RuntimeError(result.content)
            return result.structured_content

        card = await call("get_agent_card")
        assert card["limits"] == {
            "default_task_timeout_seconds": 1800,
            "max_task_timeout_seconds": 7200,
        }
        assert card["name"] == "Postcard" and "city name" in card["instructions"]
        submitted = await call(
            "send_message", message="Shanghai", request_id="demo-1", timeout_seconds=4500
        )
        first = await call("get_task", task_id=submitted["task_id"], wait_seconds=5)
        assert first["status"] == "completed" and first["message"] == "City saved.", first
        assert first["timeout_seconds"] == 4500
        second = await call(
            "send_message",
            message="Write a postcard",
            context_id=first["context_id"],
            accept_files=True,
            request_id="demo-2",
        )
        final = await call("get_task", task_id=second["task_id"], wait_seconds=5)
        assert final["status"] == "completed", final
        assert final["timeout_seconds"] == 1800
        async with httpx.AsyncClient(trust_env=False) as http:
            file = final["files"][0]
            download = await http.get(file["ref"])
            assert download.raise_for_status().text == "Greetings from Shanghai!"
            print(f"{file['name']} — {download.text}")


async def main(executable):
    port = free_port()
    with tempfile.TemporaryDirectory() as root:
        guide = Path(root) / "guide.md"
        guide.write_text("Send a city name, then ask for a postcard in the same context.")
        with process(
            executable,
            "--acp",
            sys.executable,
            "--cwd",
            root,
            "--state-dir",
            str(Path(root) / "state"),
            "--name",
            "Postcard",
            "--instructions",
            str(guide),
            "--port",
            str(port),
            "--file-mode",
            "shared",
            "--file-dir",
            str(Path(root) / "files"),
            "--",
            str(Path(__file__).with_name("demo_agent.py").resolve()),
        ) as bridge:
            await ready(bridge, port)
            await check(port)
    print("PASS: ACP to MCP, multi-turn task and file download")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable", default="a2a-mcp")
    os.environ["no_proxy"] = os.environ["NO_PROXY"] = "localhost,127.0.0.1"
    asyncio.run(main(parser.parse_args().executable))
