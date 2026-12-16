"""A2A SDK boundary. A subscription is only a hint to re-read the authoritative task."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing, asynccontextmanager, nullcontext, suppress
from copy import deepcopy
from typing import Any, Protocol, cast
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from a2a.client import Client, ClientConfig, ClientFactory
from a2a.client.card_resolver import parse_agent_card
from a2a.types import a2a_pb2 as a2a
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH, TransportProtocol
from a2a.utils.errors import A2AError
from google.protobuf.json_format import MessageToDict, ParseError

from .config import Settings, check_url
from .local import AcpAgent

Reply = a2a.Message | a2a.Task
RUNNING = {a2a.TASK_STATE_SUBMITTED, a2a.TASK_STATE_WORKING}
INTERRUPTED = {a2a.TASK_STATE_INPUT_REQUIRED, a2a.TASK_STATE_AUTH_REQUIRED}


class AuthenticationError(A2AError):
    """Raised before RPC response parsing when the upstream rejects credentials."""


async def _check_auth(response: httpx.Response) -> None:
    if response.status_code in {401, 403}:
        await response.aclose()
        raise AuthenticationError("A2A access denied. Check A2A_AUTH_TOKEN.")


def _endpoint(cfg: Settings, advertised: str) -> str:
    # The configured origin is the trust boundary for credentials. Cards often
    # advertise localhost, container DNS or 0.0.0.0 behind a reverse proxy.
    if cfg.rpc_url:
        return cfg.rpc_url
    origin = urlsplit(cfg.url)
    path = urlsplit(advertised).path or "/"
    target = origin._replace(path=path if path.startswith("/") else f"/{path}").geturl()
    check_url(target)
    return target


class Backend(Protocol):
    """The bridge uses A2A value objects without requiring an A2A transport."""

    cfg: Settings
    card: dict[str, Any]

    async def send(
        self,
        parts: list[a2a.Part],
        context_id: str | None,
        task_id: str | None,
        request_id: str | None,
    ) -> Reply: ...

    async def snapshot(self, task_id: str) -> a2a.Task: ...
    async def get(self, task_id: str, wait_seconds: float = 0) -> a2a.Task: ...
    async def cancel(self, task_id: str) -> a2a.Task: ...


@asynccontextmanager
async def connect(cfg: Settings) -> AsyncIterator[Backend]:
    if isinstance(cfg.agent, AcpAgent):
        from .acp_backend import AcpBackend

        backend = AcpBackend(cfg, cfg.agent)
        try:
            yield backend
        finally:
            await backend.close()
        return

    headers = {"Authorization": f"Bearer {cfg.a2a_token}"} if cfg.a2a_token else {}
    local = cfg.agent.transport(cfg.task_timeout, cfg.description) if cfg.agent else nullcontext()
    async with (
        local as transport,
        httpx.AsyncClient(
            transport=transport,
            headers=headers,
            timeout=cfg.request_timeout,
            trust_env=False,
            follow_redirects=False,
            event_hooks={"response": [_check_auth]},
        ) as http,
    ):
        url = cfg.url.rstrip("/")
        if not url.endswith(".json"):
            url += AGENT_CARD_WELL_KNOWN_PATH
        response = await http.get(url, headers={"A2A-Version": "1.0"})
        if response.status_code in {400, 406}:
            response = await http.get(url)
        response.raise_for_status()
        raw = response.json()
        try:
            card = parse_agent_card(deepcopy(raw))
        except ParseError as exc:
            raise ValueError("Invalid A2A Agent Card") from exc
        if not card.name.strip():
            raise ValueError("Agent Card has no name")
        for iface in card.supported_interfaces:
            if iface.protocol_binding == TransportProtocol.JSONRPC:
                iface.url = _endpoint(cfg, iface.url)

        def client(streaming: bool) -> Client:
            config = ClientConfig(httpx_client=http, streaming=streaming, polling=not streaming)
            return ClientFactory(config).create(card)

        async with client(False) as rpc, client(True) as events:
            # HTTPX buffers ASGI response bodies. Poll local tasks to avoid buffering
            # an entire SSE stream or hanging when a task pauses for input.
            streaming = transport is None and bool(card.capabilities.streaming)
            yield Upstream(cfg, raw, rpc, events, streaming)


class Upstream:
    def __init__(
        self, cfg: Settings, card: dict[str, Any], rpc: Client, events: Client, streaming: bool
    ) -> None:
        self.cfg = cfg
        self.card = card
        self.rpc = rpc
        self.events = events
        self.streaming = streaming

    async def send(
        self,
        parts: list[a2a.Part],
        context_id: str | None,
        task_id: str | None,
        request_id: str | None,
    ) -> Reply:
        message = a2a.Message(
            role=a2a.ROLE_USER,
            message_id=request_id or uuid4().hex,
            parts=parts,
            context_id=context_id,
            task_id=task_id,
        )
        request = a2a.SendMessageRequest(
            message=message,
            configuration=a2a.SendMessageConfiguration(return_immediately=True, history_length=0),
        )
        stream = cast(AsyncGenerator[a2a.StreamResponse, None], self.rpc.send_message(request))
        async with aclosing(stream):
            response = await anext(stream)
        if response.HasField("message"):
            return response.message
        if not response.task.id:
            raise ValueError("Empty task identifier")
        return response.task

    async def snapshot(self, task_id: str) -> a2a.Task:
        return await self.rpc.get_task(a2a.GetTaskRequest(id=task_id, history_length=0))

    async def cancel(self, task_id: str) -> a2a.Task:
        return await self.rpc.cancel_task(a2a.CancelTaskRequest(id=task_id))

    async def _subscribe(self, task_id: str) -> None:
        request = a2a.SubscribeToTaskRequest(id=task_id)
        stream = cast(AsyncGenerator[a2a.StreamResponse, None], self.events.subscribe(request))
        async with aclosing(stream):
            async for event in stream:
                if event.HasField("task") and event.task.status.state not in RUNNING:
                    return
                if (
                    event.HasField("status_update")
                    and event.status_update.status.state not in RUNNING
                ):
                    return

    async def get(self, task_id: str, wait_seconds: float = 0) -> a2a.Task:
        deadline = asyncio.get_running_loop().time() + wait_seconds
        initial_timeout = (
            min(wait_seconds, self.cfg.request_timeout)
            if wait_seconds
            else self.cfg.request_timeout
        )
        async with asyncio.timeout(initial_timeout):
            task = await self.snapshot(task_id)
        if not wait_seconds or task.status.state not in RUNNING:
            return task
        # Always close the stream before returning. Completion may race SubscribeToTask,
        # or an older upstream may advertise SSE but not implement resubscription.
        try:
            async with asyncio.timeout_at(deadline):
                if self.streaming:
                    with suppress(
                        A2AError, httpx.HTTPError, NotImplementedError, ValueError, TimeoutError
                    ):
                        await self._subscribe(task_id)
                    task = await self.snapshot(task_id)
                while task.status.state in RUNNING:
                    # Reserve time for a final poll even for a one-second wait.
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining < 0.02:
                        break
                    interval = min(self.cfg.poll_interval, remaining * 0.9)
                    await asyncio.sleep(interval)
                    task = await self.snapshot(task_id)
                    if interval < self.cfg.poll_interval:
                        break
        except TimeoutError:
            pass  # The wait ended. The upstream task is still running.
        return task


def render(reply: Reply) -> dict[str, Any]:
    """Keep structured, file and text Parts intact, excluding the input history."""
    if isinstance(reply, a2a.Task):
        status = a2a.TaskState.Name(reply.status.state).removeprefix("TASK_STATE_").lower()
        result: dict[str, Any] = {"task_id": reply.id, "status": status}
        message = reply.status.message
        if reply.artifacts:
            result["artifacts"] = [MessageToDict(a) for a in reply.artifacts]
    else:
        message = reply
        result = {"status": "completed", "message_id": message.message_id}
    if reply.context_id:
        result["context_id"] = reply.context_id
    result["message"] = "".join(p.text for p in message.parts if p.HasField("text"))
    if any(not p.HasField("text") for p in message.parts):
        result["parts"] = [MessageToDict(p) for p in message.parts]
    if not result["message"] and isinstance(reply, a2a.Task) and reply.status.state not in RUNNING:
        result["message"] = "\n".join(
            p.text for a in reply.artifacts for p in a.parts if p.HasField("text")
        )
    return result
