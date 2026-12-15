import asyncio
import json
import re
from pathlib import Path

import httpx
import pytest
from a2a.types.a2a_pb2 import Part
from conftest import Agent, call, gateway
from mcp import Client

from a2a_mcp.config import Settings
from a2a_mcp.files.store import FileStore
from a2a_mcp.limits import BridgeError


class FileAgent(Agent):
    async def invoke(self, user_input, context_id=None, **kwargs):
        self.calls.append(user_input)
        if user_input == "no files":
            return "plain reply"
        if user_input.startswith("native"):
            part = kwargs["context"].message.parts[1]
            assert part.filename == "sales.csv" and part.url.startswith("https://")
            return [Part(text="OK"), Part(raw=b"native bytes", filename="data.bin")]
        ref = json.loads(re.search(r"^Input: (.*)$", user_input, re.M)[1])["ref"]
        async with httpx.AsyncClient(trust_env=False) as http:
            if ref.startswith("http"):
                data = (await http.get(ref)).raise_for_status().content
                self.endpoint = re.search(r"^Upload endpoint: (.*)$", user_input, re.M)[1]
                for name in ("report.txt", "b.csv"):
                    r = await http.post(self.endpoint, files={"file": (name, data[::-1])})
                    r.raise_for_status()
            else:
                data = await asyncio.to_thread(Path(ref).read_bytes)
                out = Path(re.search(r"^Write .*directory: (.*)$", user_input, re.M)[1])
                (out / "report.txt").write_bytes(data[::-1])
                (out / "b.csv").write_bytes(data[::-1])
                (out / "bad").symlink_to(Path(ref))
        return "ready"


@pytest.mark.parametrize("mode", ["off", "http", "shared"])
async def test_file_discovery_and_submission_guidance(tmp_path, mode):
    async with (
        gateway(Agent(), file_mode=mode, file_dir=tmp_path, instructions="Private guide") as url,
        Client(url + "/mcp") as client,
    ):
        tools = {t.name: t for t in (await client.list_tools()).tools}
        card = tools["get_agent_card"].description
        send = tools["send_message"].description
        assert "Bridge Test — Answer test questions" in card
        assert "Private guide" not in str(tools) + client.instructions
        assert (await call(client, "get_agent_card"))["instructions"] == "Private guide"
        assert "HTTP GET" not in str(tools)
        if mode == "off":
            assert "file" not in card.lower() and "file" not in send.lower()
            assert "prepare_upload" not in tools
            assert "files" not in tools["send_message"].input_schema["properties"]
            return
        assert "Supports file inputs and outputs via managed file exchange." in card
        assert "prepare_upload" not in card
        assert "prepare_upload" in send and "file reference" in send
        assert "Do not inline large file contents or send local filesystem paths" in send
        assert "without pasting the file" in send
        assert "accept_files=true" in send


@pytest.mark.parametrize("mode", ["http", "shared"])
async def test_roundtrip(tmp_path, mode):
    agent = FileAgent()
    async with (
        gateway(agent, file_mode=mode, file_dir=tmp_path) as url,
        httpx.AsyncClient(trust_env=False) as h,
        Client(url + "/mcp") as c,
    ):
        payload = b"test\x00data"
        p = await call(c, "prepare_upload", filename="数据.csv", size=len(payload))
        for step in ("HTTP PUT", "raw file bytes", "upload_url", "HTTP 201", "send_message.files"):
            assert step in p["instructions"]
        assert (await h.get(p["file"]["ref"])).status_code == 404
        assert (await h.put(p["upload_url"], content=b"short")).status_code == 409
        ok = await h.put(p["upload_url"], content=payload)
        assert ok.status_code == 201, ok.text
        assert ok.json()["size"] == len(payload)
        assert (await h.put(p["upload_url"], content=payload)).status_code == 404
        assert (await h.get(p["file"]["ref"])).content == payload
        args = {
            "message": "process",
            "files": [p["file"]],
            "accept_files": True,
            "request_id": "op1",
        }
        res = await call(c, "send_message", **args)
        assert "instructions" not in res
        assert await call(c, "send_message", **args) == res
        reply = await c.call_tool("get_task", {"task_id": res["task_id"], "wait_seconds": 3})
        assert not reply.is_error
        answer = reply.structured_content
        assert json.loads(reply.content[0].text) == answer
        for step in ("files[].ref", "HTTP GET", "local destination"):
            assert step in answer["instructions"]
        assert answer["message"] == "ready", answer
        assert sorted(f["name"] for f in answer["files"]) == ["b.csv", "report.txt"]
        for f in answer["files"]:
            assert (await h.get(f["ref"])).content == payload[::-1]
        if mode == "shared":
            assert "file_warnings" in answer
        else:
            assert (
                await h.post(agent.endpoint, files={"file": ("late.txt", b"bad")})
            ).status_code == 404
        repeated = await call(c, "get_task", task_id=res["task_id"])
        assert repeated == answer
        plain = await call(c, "send_message", message="no files")
        text = await call(c, "get_task", task_id=plain["task_id"], wait_seconds=2)
        assert "instructions" not in text
        assert agent.calls[0].startswith("process")
        assert agent.calls[1:] == ["no files"]


async def test_native(tmp_path):
    async with (
        gateway(FileAgent(), file_mode="http", file_dir=tmp_path, native_files=True) as url,
        httpx.AsyncClient(trust_env=False) as h,
        Client(url + "/mcp") as c,
    ):
        res = await call(
            c,
            "send_message",
            message="native",
            accept_files=True,
            files=[{"name": "sales.csv", "ref": "https://example.com/sales.csv"}],
        )
        answer = await call(c, "get_task", task_id=res["task_id"], wait_seconds=3)
        assert answer["status"] == "completed", answer
        assert "HTTP GET" in answer["instructions"]
        assert "raw" not in answer["artifacts"][0]["parts"][1]
        assert (await h.get(answer["files"][0]["ref"])).content == b"native bytes"


async def test_invalid_files(tmp_path):
    async with (
        gateway(
            Agent(), file_mode="http", file_dir=tmp_path, max_file_size=8, storage_limit=10
        ) as url,
        httpx.AsyncClient(trust_env=False) as h,
        Client(url + "/mcp") as c,
    ):
        for name in ["../passwords", "x/y", "..", "<html>", "bad\nfile", ""]:
            assert (await c.call_tool("prepare_upload", {"filename": name})).is_error
        for ref in [
            "file:///etc/hosts",
            "ftp://host/in",
            "http://one:two@test.invalid/path",
            "javascript:bad",
        ]:
            assert (
                await c.call_tool(
                    "send_message", {"message": "x", "files": [{"ref": ref, "name": "x"}]}
                )
            ).is_error
        p = await call(c, "prepare_upload", filename="ok")
        assert (await h.put(p["upload_url"], content=b"x" * 9)).status_code == 413
        assert (await h.put(p["upload_url"], content=b"x" * 8)).status_code == 201
        p2 = await call(c, "prepare_upload", filename="ok")
        assert (await h.put(p2["upload_url"], content=b"x" * 3)).status_code == 413
        assert (await h.put(p2["upload_url"], content=b"x" * 2)).status_code == 201


async def test_storage_recovery(tmp_path):
    cfg = Settings("http://localhost:1", file_mode="http", file_dir=tmp_path)
    store = FileStore(cfg)
    ex = store.new_exchange(True)
    ex.task = "test-task"
    store.save(ex)
    store.prepare("a.txt", 2)
    item = next(iter(store.items.values()))

    async def chunks():
        yield b"ab"

    await store.write(item, chunks())
    recovered = FileStore(cfg)
    stored = recovered.items[item.key]
    assert recovered.for_task("test-task").key == ex.key
    assert recovered.blob(stored).read_bytes() == b"ab"
    with pytest.raises(BridgeError):
        await recovered.write(stored, chunks())
    stored.expires = 0
    recovered.sweep()
    assert not recovered.blob(stored).exists() and recovered.used == 0


async def test_file_ref_forwarding_between_independent_servers(tmp_path):
    """No caller download/re-upload, and no common disk between providers."""
    async with (
        gateway(Agent(), file_mode="http", file_dir=tmp_path / "one") as first,
        gateway(FileAgent(), file_mode="http", file_dir=tmp_path / "two") as second,
        Client(first + "/mcp") as publisher,
        Client(second + "/mcp") as consumer,
        httpx.AsyncClient(trust_env=False) as http,
    ):
        p = await call(publisher, "prepare_upload", filename="file.txt")
        await http.put(p["upload_url"], content=b"external")
        res = await call(
            consumer, "send_message", message="reverse", files=[p["file"]], accept_files=True
        )
        task = await call(consumer, "get_task", task_id=res["task_id"], wait_seconds=3)
        link = task["files"][0]["ref"]
        assert link.startswith(second)
        assert (await http.get(link)).content == b"lanretxe"


async def test_unpolled_task_closes_upload(tmp_path):
    class Provider(Agent):
        async def invoke(self, user_input, context_id=None, **kwargs):
            self.endpoint = re.search(r"^Upload endpoint: (.*)$", user_input, re.M)[1]
            self.started.set()
            return "done"

    agent = Provider()
    async with (
        gateway(agent, file_mode="http", file_dir=tmp_path) as base,
        Client(base + "/mcp") as client,
        httpx.AsyncClient(trust_env=False) as http,
    ):
        sent = await call(client, "send_message", message="no files", accept_files=True)
        await asyncio.wait_for(agent.started.wait(), 2)
        async with asyncio.timeout(3):
            while (await http.post(agent.endpoint)).status_code != 404:  # noqa: ASYNC110 - remote state
                await asyncio.sleep(0.1)
        task = await call(client, "get_task", task_id=sent["task_id"])
        assert task["status"] == "completed" and "file_warnings" in task
        assert "instructions" not in task


async def test_inbox(tmp_path):
    async with (
        gateway(FileAgent(), file_mode="shared", file_dir=tmp_path) as url,
        Client(url + "/mcp") as c,
    ):
        file = tmp_path / "inbox" / "data.txt"
        await asyncio.to_thread(file.write_text, "local")
        sent = await call(
            c,
            "send_message",
            message="reverse",
            accept_files=True,
            files=[{"name": file.name, "ref": file.as_uri()}],
        )
        task = await call(c, "get_task", task_id=sent["task_id"], wait_seconds=3)
        assert len(task["files"]) == 2
        bad = tmp_path / "inbox" / "outside.txt"
        bad.symlink_to(tmp_path / "secret")
        assert (
            await c.call_tool(
                "send_message",
                {"message": "read", "files": [{"name": bad.name, "ref": bad.as_uri()}]},
            )
        ).is_error


async def test_staged_inputs_count_toward_quota(tmp_path):
    store = FileStore(
        Settings("http://localhost:9", file_dir=tmp_path, file_mode="shared", storage_limit=5)
    )
    ex = store.new_exchange(False)

    async def chunks():
        yield b"abc"

    await store.stage_input(ex, "a", chunks())
    with pytest.raises(BridgeError, match="Storage limit"):
        await store.stage_input(ex, "b", chunks())
    recovered = FileStore(store.cfg)
    assert recovered.used == 3
    recovered.exchanges[ex.key].expires = 0
    recovered.sweep()
    assert recovered.used == 0


@pytest.mark.parametrize("mode", ["http", "shared"])
async def test_remote_port_file_urls(mode, tmp_path):
    """Simulate the Host passed through by SSH, exercising both ports in one task."""
    agent = FileAgent()
    remote = "http://127.0.0.1:18011"
    forwarded = {"host": "127.0.0.1:18011", "origin": remote}
    async with (
        gateway(
            agent,
            file_mode=mode,
            file_dir=tmp_path,
            ssh_reverse="host",
            ssh_remote_port=18011,
            mcp_token="secret",
        ) as base,
        httpx.AsyncClient(trust_env=False) as http,
    ):

        async def tool(headers, name, **args):
            req = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            }
            resp = await http.post(
                base + "/mcp",
                headers={
                    **headers,
                    "authorization": "Bearer secret",
                    "accept": "application/json, text/event-stream",
                },
                json=req,
            )
            data = resp.raise_for_status().json()["result"]
            assert not data.get("isError"), data
            return data["structuredContent"]

        assert (await http.post(base + "/mcp", headers=forwarded)).status_code == 401
        assert (
            await http.post(base + "/mcp", headers={"host": "127.0.0.1:18012"})
        ).status_code == 421
        p = await tool(forwarded, "prepare_upload", filename="sample.txt")
        assert p["upload_url"].startswith(remote + "/files/uploads/")
        assert p["file"]["ref"].startswith(remote + "/files/")
        upload = await http.put(
            p["upload_url"].replace(remote, base), headers=forwarded, content=b"sample"
        )
        assert upload.status_code == 201
        assert upload.json()["ref"] == p["file"]["ref"]
        task = await tool(
            forwarded,
            "send_message",
            message="reverse",
            request_id="shared",
            files=[p["file"]],
            accept_files=True,
        )
        local_ref = {**p["file"], "ref": p["file"]["ref"].replace(remote, base)}
        retry = await tool(
            {},
            "send_message",
            message="reverse",
            request_id="shared",
            files=[local_ref],
            accept_files=True,
        )
        assert retry["task_id"] == task["task_id"]
        args = {"task_id": task["task_id"], "wait_seconds": 4}
        here, there = await asyncio.gather(
            tool({}, "get_task", **args), tool(forwarded, "get_task", **args)
        )
        assert here["status"] == there["status"] == "completed", there
        assert len(agent.calls) == 1
        if mode == "http":
            assert base + "/files/" in agent.calls[0] and agent.endpoint.startswith(
                base + "/files/"
            )
        assert remote not in agent.calls[0]
        assert len(here["files"]) == len(there["files"]) == 2
        for local_file, remote_file in zip(here["files"], there["files"], strict=True):
            assert remote_file["ref"].startswith(remote + "/files/")
            assert remote_file["ref"].replace(remote, base) == local_file["ref"]
            assert (await http.get(local_file["ref"], headers=forwarded)).content == b"elpmas"
