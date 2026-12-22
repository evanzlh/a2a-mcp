"""Direct ACP transport. Each live MCP context owns one stdio worker."""

import asyncio
import json
import logging
import sqlite3
import time
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import uuid4

import acp
from acp import schema
from acp.client import ClientSideConnection
from acp.task import MessageSender

from . import __version__
from .acp_process import worker_stdio
from .config import Settings
from .limits import BridgeError, Result
from .progress import PROGRESS_GUIDANCE, WorkerReply
from .sessions import SessionStore

log = logging.getLogger(__name__)
_MAX_TASKS = 1024
WORKER_GUIDANCE = (
    "\n\nStay within the delegated scope and constraints. "
    "Match investigation depth to the task. For information requests, default to read-only actions. "
    "Make changes, create files or produce other deliverables only as required by the task. "
    "Answer directly and concisely, with the level of detail the task requires." + PROGRESS_GUIDANCE
)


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


Status = Literal["working", "completed", "failed", "canceled"]
CancelReason = Literal["timeout", "client_request", "agent"]
PromptDelivery = Literal["acp_append", "user_message"]


@dataclass
class Turn:
    context_id: str
    prompt: str
    timeout_seconds: float
    started_at: float = field(default_factory=lambda: asyncio.get_running_loop().time())
    finished_at: float | None = None
    cancel_reason: CancelReason | None = None
    task_id: str = field(default_factory=lambda: uuid4().hex)
    done: asyncio.Event = field(default_factory=asyncio.Event)
    state: Status = "working"
    message: str = ""
    reply: WorkerReply = field(default_factory=WorkerReply)
    accepts_files: bool = False
    denied: bool = False
    checkpointed: bool = False
    session_warning: str = ""
    system_prompt_delivery: PromptDelivery | None = None
    expires: float = float("inf")
    # MCP Tasks exposes wall-clock timestamps. Keep deadlines on the monotonic clock.
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime | None = None

    def finish(self, state: Status, message: str, ttl: int) -> None:
        if self.done.is_set():
            return
        self.state, self.message = state, message
        self.finished_at = asyncio.get_running_loop().time()
        self.updated_at = datetime.now(UTC)
        self.prompt = ""
        self.reply.close()
        self.expires = time.monotonic() + ttl
        self.done.set()

    def cancel(self, reason: CancelReason, ttl: int) -> None:
        if self.done.is_set():
            return
        self.cancel_reason = reason
        if reason == "timeout":
            message = f"Task exceeded its execution timeout of {self.timeout_seconds:g} seconds."
        elif reason == "client_request":
            message = "Task canceled by the client."
        else:
            message = "Task canceled by the agent."
        self.finish("canceled", message, ttl)

    def snapshot(self) -> Result:
        end = (
            self.finished_at if self.finished_at is not None else asyncio.get_running_loop().time()
        )
        result: Result = dict(
            task_id=self.task_id,
            context_id=self.context_id,
            status=self.state,
            message=self.message,
            timeout_seconds=self.timeout_seconds,
            elapsed_seconds=round(end - self.started_at, 3),
        )
        if self.reply.progress:
            result["progress"] = self.reply.progress.copy()
        if self.cancel_reason:
            result["cancel_reason"] = self.cancel_reason
        if self.denied:
            result["permission_denied"] = True
        if self.session_warning:
            result["session_warning"] = self.session_warning
        if self.system_prompt_delivery:
            result["system_prompt_delivery"] = self.system_prompt_delivery
        return result


async def _close_session(conn: ClientSideConnection, session_id: str) -> None:
    with suppress(Exception):
        async with asyncio.timeout(1):
            await conn.close_session(session_id=session_id)


class _Session:
    """Own the subprocess and serialize prompts. Never trust caller-supplied ACP session IDs."""

    def __init__(self, owner: "AcpBackend", turn: Turn, saved: str | None):
        self.owner = owner
        self.turn = turn
        self.session_id: str | None = None
        self.reader: asyncio.StreamReader | None = None
        self.ready = asyncio.Event()
        self.tools = 0
        self.kinds: dict[str, str] = {}
        self.prompting = False
        self.can_restore = False
        self.job = asyncio.create_task(self.run(saved))

    def submit(self, turn: Turn) -> None:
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
        if self.prompting and not self.turn.done.is_set() and self.session_id == session_id:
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
        if not self.prompting or self.turn.done.is_set() or session_id != self.session_id:
            return
        progress, message = self.turn.reply.progress, self.turn.message
        if isinstance(update, schema.AgentMessageChunk):
            if isinstance(update.content, schema.TextContentBlock):
                self.turn.reply.append(update.content.text, update.message_id)
        elif isinstance(update, schema.AgentPlanUpdate):
            step = next((e.content for e in update.entries if e.status == "in_progress"), "")
            self.turn.reply.plan(step)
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
        if self.turn.reply.progress != progress or self.turn.message != message:
            self.turn.updated_at = datetime.now(UTC)

    def _system_prompt(self, sessions: schema.SessionCapabilities) -> schema.SystemPrompt | None:
        cfg = self.owner.cfg
        if cfg.system_prompt is None:
            return None
        if sessions.system_prompt is not None:
            return schema.SystemPrompt(
                mode="append", content=[schema.TextContentBlock(text=cfg.system_prompt)]
            )
        if cfg.system_prompt_strict:
            error = "Worker does not advertise ACP systemPrompt. Strict mode blocked the task."
            log.error(error)
            raise BridgeError(error)
        return None

    async def _prompt(self, conn: ClientSideConnection, guidance: str) -> None:
        assert self.session_id is not None
        self.tools = 0
        self.kinds.clear()
        self.prompting = True
        try:
            response = await conn.prompt(
                session_id=self.session_id,
                prompt=[
                    schema.TextContentBlock(text=self.turn.prompt),
                    schema.TextContentBlock(text=guidance),
                ],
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
            self.turn.cancel("agent", self.owner.cfg.request_ttl)
            return
        answer = self.turn.reply.answer()
        state: Status
        if answer is None:
            state, reply = "failed", "ACP reply too large. Use file exchange."
        elif reason != "end_turn":
            state, reply = "failed", f"ACP stopped: {reason}."
        elif not answer and self.turn.denied:
            state, reply = "failed", "ACP tool permission denied."
        else:
            state, reply = "completed", answer
        if state == "completed" and self.can_restore:
            try:
                self.owner.store.save(self.turn.context_id, self.session_id)
                self.turn.checkpointed = True
            except sqlite3.Error:
                # The prompt has already executed. Do not turn a storage failure
                # into a failed task that the caller might retry.
                self.turn.session_warning = "Could not save the session for later recovery."
                log.warning("Could not persist ACP session")

        self.turn.finish(state, reply, self.owner.cfg.request_ttl)

    async def run(self, saved: str | None) -> None:
        agent = self.owner.agent
        cwd = str(agent.cwd)

        failure = "ACP agent disconnected. Check the executable and its login."
        try:
            previous = self.owner.retiring.get(self.turn.context_id)
            if previous:
                # Wait until native history has been flushed and the old process is gone.
                await asyncio.wait([previous])
            # The SDK router accepts partial clients. Do not register filesystem, terminal
            # or other optional handlers; we don't advertise these capabilities.
            async with (
                self.owner.slots,
                worker_stdio(agent) as (reader, writer),
                AsyncExitStack() as stack,
            ):
                self.reader = reader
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
                    native_prompt = self._system_prompt(sessions)
                    if saved:
                        failure = "Could not restore the ACP context. Start a new task."
                        if not self.can_restore:
                            return
                    # Never retry a failed session request at a weaker instruction level.
                    if native_prompt is not None:
                        failure = "Could not open the ACP session with the requested system prompt."
                    if saved:
                        # History replay occurs before _prompt enables session updates.
                        restore = (
                            conn.resume_session
                            if sessions.resume is not None
                            else conn.load_session
                        )
                        await restore(
                            session_id=saved, cwd=cwd, mcp_servers=[], system_prompt=native_prompt
                        )
                        self.session_id = saved
                    else:
                        session = await conn.new_session(
                            cwd=cwd, mcp_servers=[], system_prompt=native_prompt
                        )
                        self.session_id = session.session_id
                    if sessions.close is not None:
                        stack.push_async_callback(_close_session, conn, self.session_id)
                    if agent.mode:
                        failure = "Could not set the requested ACP session mode."
                        await conn.set_session_mode(session_id=self.session_id, mode_id=agent.mode)
                if saved:
                    self.owner.store.consume(self.turn.context_id, saved)
                delivery: PromptDelivery | None = None
                guidance = WORKER_GUIDANCE
                if native_prompt is not None:
                    delivery = "acp_append"
                    log.info("Worker system prompt delivered via ACP systemPrompt (append).")
                elif self.owner.cfg.system_prompt is not None:
                    delivery = "user_message"
                    guidance = (
                        "\n\nWorker instructions:\n" + self.owner.cfg.system_prompt + guidance
                    )
                    log.warning(
                        "Worker does not advertise ACP systemPrompt. Falling back to user-message "
                        "instructions on every turn. Use --system-prompt-strict to forbid fallback."
                    )
                failure = "ACP prompt failed or the agent disconnected."
                while True:
                    self.ready.clear()
                    self.turn.system_prompt_delivery = delivery
                    await self._prompt(conn, guidance)
                    await self.ready.wait()
        except BridgeError as exc:
            failure = str(exc)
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
            self.turn.finish("failed", failure, self.owner.cfg.request_ttl)


class AcpBackend:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.agent = cfg.agent
        self.store = SessionStore(cfg)
        self.slots = asyncio.Semaphore(cfg.max_concurrent)
        self.sessions: dict[str, _Session] = {}
        self.retiring: dict[str, asyncio.Task[None]] = {}
        self.turns: dict[str, Turn] = {}
        self.jobs: set[asyncio.Task[None]] = set()
        self.sweeper = asyncio.create_task(self._sweep())

    @property
    def active(self) -> int:
        return sum(not s.turn.done.is_set() for s in self.sessions.values())

    def _retire(self, session: _Session) -> None:
        context = session.turn.context_id
        del self.sessions[context]
        self.retiring[context] = session.job
        session.job.add_done_callback(lambda _: self.retiring.pop(context, None))
        session.job.cancel()

    def _prune(self) -> None:
        now = time.monotonic()
        for session in list(self.sessions.values()):
            if session.turn.expires <= now or (
                session.turn.done.is_set() and session.reader and session.reader.at_eof()
            ):
                self._retire(session)
        self.turns = {k: v for k, v in self.turns.items() if v.expires > now}

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(min(60, self.cfg.request_ttl))
            self._prune()
            try:
                self.store.prune()
            except sqlite3.Error:
                log.warning("Could not prune expired ACP sessions")

    def send(self, prompt: str, context_id: str | None, timeout_seconds: float) -> Turn:
        self._prune()
        if len(self.turns) >= _MAX_TASKS:
            raise BridgeError("ACP task history is full. Retry after older tasks expire.")
        turn = Turn(context_id or uuid4().hex, prompt, timeout_seconds)
        if context_id and context_id in self.sessions:
            session = self.sessions[context_id]
            if session.turn.checkpointed:
                assert session.session_id
                self.store.consume(context_id, session.session_id)
            session.submit(turn)
        else:
            if self.active >= self.cfg.max_concurrent:
                raise BridgeError("All ACP workers are busy.")
            saved = self.store.lookup(context_id) if context_id else None
            if len(self.sessions) >= self.cfg.max_concurrent:
                # Running turns expire at infinity and so can never be evicted.
                oldest = min(self.sessions.values(), key=lambda s: s.turn.expires)
                self._retire(oldest)
            session = _Session(self, turn, saved)
            self.sessions[turn.context_id] = session
            self.jobs.add(session.job)
            session.job.add_done_callback(self.jobs.discard)
        self.turns[turn.task_id] = turn
        return turn

    def find(self, task_id: str) -> Turn:
        turn = self.turns.get(task_id)
        if not turn or turn.expires <= time.monotonic():
            raise BridgeError("Task not found or expired")
        return turn

    async def cancel(self, turn: Turn, reason: CancelReason) -> None:
        if not turn.done.is_set():
            session = self.sessions[turn.context_id]
            self._retire(session)
            turn.cancel(reason, self.cfg.request_ttl)
            await asyncio.wait([session.job])

    async def close(self) -> None:
        self.sweeper.cancel()
        for session in list(self.sessions.values()):
            self._retire(session)
        await asyncio.gather(self.sweeper, *self.jobs, return_exceptions=True)
