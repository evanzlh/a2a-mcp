"""Experimental direct ACP transport. Each live MCP context owns one stdio worker."""

import asyncio
import json
import logging
import time
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, field
from io import StringIO
from typing import Any, cast
from uuid import uuid4

import acp
from a2a.types import a2a_pb2 as a2a
from a2a.utils.errors import TaskNotFoundError
from acp import schema
from acp.client import ClientSideConnection
from acp.task import MessageSender

from . import __version__
from .acp_process import worker_stdio
from .config import Settings
from .limits import BridgeError
from .local import AcpAgent

log = logging.getLogger(__name__)
_MAX_REPLY = 2 * 1024 * 1024
_MAX_TASKS = 1024


class _AgentStdio(MessageSender):
    """Bound incoming frames and keep account-only notices out of task dispatch."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        super().__init__(writer)
        self.reader = reader

    async def receive(self) -> dict[str, Any] | None:
        while line := await self.reader.readline():
            if not line.strip():
                continue
            message = json.loads(line)
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise ValueError("Invalid ACP frame")
            # Some adapters send these even though v1 clients didn't request
            # them. They are never user-visible and the SDK rejects them.
            if "id" not in message and message.get("method") in (
                "auth/status_update",
                "quota/status_update",
            ):
                continue
            return message
        return None


@dataclass
class _Turn:
    context_id: str
    prompt: str
    task_id: str = field(default_factory=lambda: uuid4().hex)
    done: asyncio.Event = field(default_factory=asyncio.Event)
    state: a2a.TaskState = a2a.TASK_STATE_WORKING
    message: str = ""
    denied: bool = False
    expires: float = float("inf")

    def finish(self, state: a2a.TaskState, message: str, ttl: int) -> None:
        if self.done.is_set():
            return
        self.state, self.message = state, message
        self.prompt = ""
        self.expires = time.monotonic() + ttl
        self.done.set()

    def snapshot(self) -> a2a.Task:
        # No mutable protobuf is shared with callers or the request replay cache.
        task = a2a.Task(id=self.task_id, context_id=self.context_id)
        task.status.state = self.state
        if self.denied:
            task.metadata["permission_denied"] = True
        if self.message:
            task.status.message.parts.add(text=self.message)
        return task


@dataclass(frozen=True)
class _Saved:
    """One bridge-issued context, never a client-supplied native session ID."""

    session_id: str
    expires: float
    retired: asyncio.Event


async def _close_session(conn: ClientSideConnection, session_id: str) -> None:
    with suppress(Exception):
        async with asyncio.timeout(1):
            await conn.close_session(session_id=session_id)


class _Session:
    """Own the subprocess and serialize prompts. Never trust caller-supplied ACP session IDs."""

    def __init__(self, owner: "AcpBackend", turn: _Turn, saved: _Saved | None):
        self.owner = owner
        self.turn = turn
        self.session_id: str | None = None
        self.ready = asyncio.Event()
        self.text = StringIO()
        self.tools = 0
        self.kinds: dict[str, str] = {}
        self.prompting = False
        self.can_restore = False
        self.job = asyncio.create_task(self.run(saved))

    def submit(self, turn: _Turn) -> None:
        if not self.turn.done.is_set():
            raise BridgeError("This context is busy. Wait for its current task to finish.")
        self.turn = turn
        self.ready.set()

    async def request_permission(
        self,
        session_id: str,
        tool_call: schema.ToolCallUpdate,
        options: list[schema.PermissionOption],
        **kwargs: Any,
    ) -> schema.RequestPermissionResponse:
        # The caller is another LLM. Ordinary messages never authorize privileged actions.
        if self.prompting and self.session_id == session_id:
            yolo = self.owner.agent.permission_mode == "yolo"
            wanted = "allow_once" if yolo else "reject_once"
            self.turn.denied |= not yolo
            for opt in options:
                if opt.kind == wanted:
                    return schema.RequestPermissionResponse(
                        outcome=schema.AllowedOutcome(option_id=opt.option_id)
                    )
            self.turn.denied = True
        return schema.RequestPermissionResponse(outcome=schema.DeniedOutcome())

    async def session_update(self, session_id: str, update: object, **kwargs: Any) -> None:
        if not self.prompting or session_id != self.session_id:
            return
        if isinstance(update, schema.AgentMessageChunk):
            remaining = _MAX_REPLY + 1 - self.text.tell()
            if remaining > 0 and isinstance(update.content, schema.TextContentBlock):
                self.text.write(update.content.text[:remaining])
        elif isinstance(update, (schema.ToolCallStart, schema.ToolCallProgress)):
            # Never export thoughts, tool titles, arguments, file paths or tool output.
            if isinstance(update, schema.ToolCallStart):
                self.tools += 1
            if update.kind:
                self.kinds[update.tool_call_id] = update.kind
            kind = self.kinds.get(update.tool_call_id, "tool")
            status = update.status or "updated"
            if status in ("completed", "failed"):
                self.kinds.pop(update.tool_call_id, None)
            self.turn.message = f"Tools started: {self.tools}. Latest: {kind} ({status})."

    async def _prompt(self, conn: ClientSideConnection) -> None:
        assert self.session_id is not None
        self.text = StringIO()
        self.tools = 0
        self.kinds.clear()
        self.prompting = True
        try:
            response = await conn.prompt(
                session_id=self.session_id, prompt=[schema.TextContentBlock(text=self.turn.prompt)]
            )
        except asyncio.CancelledError:
            self.prompting = False
            with suppress(Exception):
                async with asyncio.timeout(1):
                    await conn.cancel(session_id=self.session_id)
            raise
        finally:
            self.prompting = False
        reason = response.stop_reason
        if reason == "cancelled":
            state, reply = a2a.TASK_STATE_CANCELED, ""
        elif self.text.tell() > _MAX_REPLY:
            state, reply = a2a.TASK_STATE_FAILED, "ACP reply too large. Use file exchange."
        elif reason != "end_turn":
            state, reply = a2a.TASK_STATE_FAILED, f"ACP stopped: {reason}."
        elif not self.text.tell() and self.turn.denied:
            state, reply = a2a.TASK_STATE_FAILED, "ACP tool permission denied."
        else:
            state, reply = a2a.TASK_STATE_COMPLETED, self.text.getvalue()
        self.text.close()
        self.turn.finish(state, reply, self.owner.cfg.request_ttl)

    async def run(self, saved: _Saved | None) -> None:
        agent = self.owner.agent
        cwd = str(agent.cwd)

        failure = "ACP agent disconnected. Check the executable and its login."
        try:
            if saved:
                # The retiring process may still be flushing history or releasing a lock.
                await saved.retired.wait()
            # The SDK router accepts partial clients. Do not register filesystem, terminal
            # or other optional handlers; we don't advertise these capabilities.
            async with (
                self.owner.slots,
                worker_stdio(agent) as (reader, writer),
                AsyncExitStack() as stack,
            ):
                conn = acp.connect_to_agent(cast(acp.Client, self), _AgentStdio(reader, writer))
                stack.push_async_callback(conn.close)
                async with asyncio.timeout(self.owner.cfg.request_timeout):
                    init = await conn.initialize(
                        protocol_version=acp.PROTOCOL_VERSION,
                        client_info=schema.Implementation(name="a2a-mcp", version=__version__),
                    )
                    if init.protocol_version != acp.PROTOCOL_VERSION:
                        failure = "Unsupported ACP protocol version."
                        return
                    caps = init.agent_capabilities or schema.AgentCapabilities()
                    sessions = caps.session_capabilities or schema.SessionCapabilities()
                    self.can_restore = bool(sessions.resume is not None or caps.load_session)
                    if saved:
                        failure = "Could not restore the ACP context. Start a new task."
                        if sessions.resume is not None:
                            await conn.resume_session(
                                session_id=saved.session_id, cwd=cwd, mcp_servers=[]
                            )
                        elif caps.load_session:
                            # History replay occurs before _prompt enables session updates.
                            await conn.load_session(
                                session_id=saved.session_id, cwd=cwd, mcp_servers=[]
                            )
                        else:
                            return
                        self.session_id = saved.session_id
                    else:
                        session = await conn.new_session(cwd=cwd, mcp_servers=[])
                        self.session_id = session.session_id
                    if sessions.close is not None:
                        stack.push_async_callback(_close_session, conn, self.session_id)
                    if agent.mode:
                        failure = "Could not set the requested ACP session mode."
                        await conn.set_session_mode(session_id=self.session_id, mode_id=agent.mode)
                failure = "ACP prompt failed or the agent disconnected."
                while True:
                    self.ready.clear()
                    await self._prompt(conn)
                    await self.ready.wait()
        except acp.RequestError as exc:
            if exc.code == -32000:
                failure = "ACP authentication required. Log in on the server and start a new task."
            log.warning("ACP request failed (code %d)", exc.code)
        except TimeoutError:
            failure = "ACP initialization timed out."
        except Exception as exc:
            log.warning("ACP worker failed (%s)", type(exc).__name__)
        finally:
            if self.owner.sessions.get(self.turn.context_id) is self:
                del self.owner.sessions[self.turn.context_id]
            self.turn.finish(a2a.TASK_STATE_FAILED, failure, self.owner.cfg.request_ttl)


class AcpBackend:
    def __init__(self, cfg: Settings, agent: AcpAgent):
        self.cfg = cfg
        self.agent = agent
        self.card: dict[str, Any] = {
            "name": agent.name,
            "description": cfg.description or "",
        }
        self.slots = asyncio.Semaphore(cfg.max_concurrent)
        self.sessions: dict[str, _Session] = {}
        self.saved: dict[str, _Saved] = {}
        self.turns: dict[str, _Turn] = {}
        self.jobs: set[asyncio.Task[None]] = set()
        self.sweeper = asyncio.create_task(self._sweep())

    def _retire(self, session: _Session) -> None:
        self.sessions.pop(session.turn.context_id, None)
        session.job.cancel()

    def _prune(self) -> None:
        now = time.monotonic()
        for session in list(self.sessions.values()):
            if session.turn.expires <= now:
                self._retire(session)
        self.saved = {k: v for k, v in self.saved.items() if v.expires > now}
        self.turns = {k: v for k, v in self.turns.items() if v.expires > now}

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(min(60, self.cfg.request_ttl))
            self._prune()

    async def send(
        self,
        parts: list[a2a.Part],
        context_id: str | None,
        task_id: str | None,
        request_id: str | None,
    ) -> a2a.Task:
        if task_id:
            raise BridgeError("ACP follow-ups require context_id, not task_id.")
        self._prune()
        if len(self.turns) >= _MAX_TASKS:
            raise BridgeError("ACP task history is full. Retry after older tasks expire.")
        turn = _Turn(context_id or uuid4().hex, "".join(part.text for part in parts))
        if context_id and context_id in self.sessions:
            self.sessions[context_id].submit(turn)
        else:
            if context_id and context_id not in self.saved:
                raise BridgeError("Unknown or expired ACP context. Start a new task.")
            if len(self.sessions) >= self.cfg.max_concurrent:
                # Evict only idle subprocesses. Their completed results stay queryable.
                oldest = min(self.sessions.values(), key=lambda s: s.turn.expires)
                if not oldest.turn.done.is_set():
                    raise BridgeError("All ACP workers are busy.")
                if (
                    oldest.can_restore
                    and oldest.session_id
                    and oldest.turn.state == a2a.TASK_STATE_COMPLETED
                ):
                    retired = asyncio.Event()
                    oldest.job.add_done_callback(lambda _: retired.set())
                    self.saved[oldest.turn.context_id] = _Saved(
                        oldest.session_id, oldest.turn.expires, retired
                    )
                self._retire(oldest)
            session = _Session(self, turn, self.saved.pop(turn.context_id, None))
            self.sessions[turn.context_id] = session
            self.jobs.add(session.job)
            session.job.add_done_callback(self.jobs.discard)
        self.turns[turn.task_id] = turn
        return turn.snapshot()

    def _find(self, task_id: str) -> _Turn:
        turn = self.turns.get(task_id)
        if not turn or turn.expires <= time.monotonic():
            raise TaskNotFoundError()
        return turn

    async def snapshot(self, task_id: str) -> a2a.Task:
        return self._find(task_id).snapshot()

    async def get(self, task_id: str, wait_seconds: float = 0) -> a2a.Task:
        turn = self._find(task_id)
        if wait_seconds and not turn.done.is_set():
            with suppress(TimeoutError):
                async with asyncio.timeout(wait_seconds):
                    await turn.done.wait()
        return turn.snapshot()

    async def cancel(self, task_id: str) -> a2a.Task:
        turn = self._find(task_id)
        if not turn.done.is_set():
            session = self.sessions[turn.context_id]
            self._retire(session)
            turn.finish(a2a.TASK_STATE_CANCELED, "", self.cfg.request_ttl)
            await asyncio.shield(asyncio.gather(session.job, return_exceptions=True))
        return turn.snapshot()

    async def close(self) -> None:
        self.sweeper.cancel()
        for session in list(self.sessions.values()):
            self._retire(session)
        await asyncio.gather(self.sweeper, *self.jobs, return_exceptions=True)
