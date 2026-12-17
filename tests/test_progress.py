"""Worker reports are provisional. Preserve everything else in the final answer."""

import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from conftest import call, gateway
from mcp import Client

from a2a_mcp.progress import WorkerReply


def test_fragmentation_and_message_boundaries():
    reply = WorkerReply()
    reply.append("First line\r\n", "a")
    for char in "[progress] 处理中\r":
        reply.append(char, "a")
        assert reply.progress is None
    reply.append("\n[progress] Done", "a")
    assert reply.progress["text"] == "处理中"
    reply.append("Final", "b")
    assert reply.progress["text"] == "Done"
    reply.append(" result\n[progress] Final milestone", "b")
    assert reply.answer() == "First line\r\nFinal result\n"


def test_only_reserved_lines_are_removed():
    reply = WorkerReply()
    original = (
        "Inline [progress] example\n[progress]not a report\n[progress]  \r\n"
        "    [progress] indented code\n> [progress] quoted\n"
        "````md\n```\n[progress] example\n````\n"
        "  ~~~text\n[progress] example\n  ~~~\n"
    )
    for char in original:
        reply.append(char, None)
    assert reply.progress is None
    reply.append("[progress] actual update\nuntouched", None)
    assert reply.progress["text"] == "actual update"
    assert reply.answer() == original + "untouched"


def test_plans_fallback_and_bounded_latest_report():
    reply = WorkerReply()
    reply.plan("First step")
    first = reply.progress.copy()
    reply.plan("First step")
    assert reply.progress == first
    reply.plan("")
    assert reply.progress is None
    reply.plan("计" * 600)
    assert reply.progress["text"] == "计" * 500
    reply.append("[progress] " + "文" * 600 + "\n", None)
    reply.plan("Next step")
    assert reply.progress["text"] == "文" * 500
    reply.append("[progress] updated\n", None)
    assert reply.progress["text"] == "updated"
    assert reply.answer() == ""


def test_progress_hides_file_exchange_urls_before_truncation():
    reply = WorkerReply()
    url = "https://worker.example/app/files/exchanges/" + "secret" * 100
    reply.plan(f"Prepare upload to {url}")
    assert reply.progress["text"] == "Prepare upload to [file reference]"
    reply.append(f"[progress] Uploaded using {url}\nFinal", None)
    assert reply.progress["text"] == "Uploaded using [file reference]"
    assert reply.answer() == "Final"


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_concurrent_progress_through_mcp(tmp_path, mode, monkeypatch):
    stamp = datetime(2026, 12, 17, 8, 32, 15, tzinfo=UTC)
    monkeypatch.setattr("a2a_mcp.progress.datetime", Mock(now=lambda tz: stamp.astimezone(tz)))
    async with (
        gateway(trace=tmp_path) as base,
        Client(base + "/mcp", mode=mode) as client,
    ):
        tools = {t.name: t for t in (await client.list_tools()).tools}
        description = tools["get_task"].description
        assert "For interactive tasks, briefly relay new, substantive" in description
        assert "progress.text to the user before polling again" in description
        assert "unchanged updates" in description and "routine tool activity" in description
        assert "provisional" in description
        report = await call(client, "send_message", message="milestone")
        plan = await call(client, "send_message", message="plan-only")
        assert "progress" not in report and "progress" not in plan

        async def poll(task, expected):
            result = await client.call_tool(
                "get_task", dict(task_id=task["task_id"], wait_seconds=1)
            )
            status = result.structured_content
            assert status == json.loads(result.content[0].text)
            assert status["status"] == "working" and status["elapsed_seconds"] >= 1
            assert status["message"] == "Tools started: 1. Latest: read (completed)."
            assert "Final" not in str(status) and "NOT_FOR_CLIENTS" not in str(status)
            progress = status["progress"]
            assert set(progress) == {"text", "updated_at"} and progress["text"] == expected
            assert progress["updated_at"] == "2026-12-17T08:32:15Z"
            again = await call(client, "get_task", task_id=task["task_id"])
            assert again["progress"] == progress

        try:
            await asyncio.gather(poll(report, "已发现三次重启"), poll(plan, "Inspecting logs"))
        finally:
            (tmp_path / "release").touch()
        for task in (report, plan):
            done = await call(client, "get_task", task_id=task["task_id"], wait_seconds=3)
            assert done["status"] == "completed" and done["message"] == "Final answer"
            assert "progress" not in done
        followup = await call(
            client, "send_message", message="hold", context_id=report["context_id"]
        )
        snap = await call(client, "get_task", task_id=followup["task_id"])
        assert "progress" not in snap
        await call(client, "cancel_task", task_id=followup["task_id"])


@pytest.mark.parametrize("expires", [False, True])
async def test_canceled_task_drops_progress(expires):
    async with gateway() as base, Client(base + "/mcp") as client:
        task = await call(
            client, "send_message", message="hold-report", timeout_seconds=1 if expires else 10
        )
        task_id = task["task_id"]
        async with asyncio.timeout(3):
            while True:
                snap = await call(client, "get_task", task_id=task_id)
                assert snap["status"] == "working"
                if "progress" in snap:
                    break
                await asyncio.sleep(0.02)
        assert snap["progress"]["text"] == "Checking logs"
        if expires:
            final = await call(client, "get_task", task_id=task_id, wait_seconds=3)
            assert final["cancel_reason"] == "timeout"
        else:
            final = await call(client, "cancel_task", task_id=task_id)
            assert final["cancel_reason"] == "client_request"
        assert final["status"] == "canceled" and "progress" not in final
