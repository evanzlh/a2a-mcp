"""Per-process admission control and bounded request replay."""

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from a2a.types import a2a_pb2 as a2a
from a2a.utils.errors import TaskNotFoundError

from .upstream import RUNNING, Backend

log = logging.getLogger(__name__)
Result = dict[str, Any]


class BridgeError(Exception):
    """A safe, actionable message that may be sent to a tool caller."""


@dataclass
class Entry:
    digest: bytes
    operation: asyncio.Task[Result]
    expires: float


class Limits:
    """Owned by a single event loop. Admission has no await points."""

    def __init__(self, upstream: Backend, finished: Callable[[a2a.Task], Awaitable[None]]) -> None:
        self._finished = finished
        self.upstream = upstream
        self.cfg = upstream.cfg
        self._recent: deque[float] = deque()
        self._requests: dict[str, Entry] = {}
        self._pending: set[asyncio.Task[Result]] = set()
        self._active: dict[str, asyncio.Task[None]] = {}

    def observe(self, reply: a2a.Task, *, submitted: bool = False) -> None:
        if reply.status.state in RUNNING:
            if submitted and reply.id not in self._active:
                self._active[reply.id] = asyncio.create_task(self._watch(reply.id))
        else:
            self.release(reply.id)

    def release(self, task_id: str) -> None:
        watcher = self._active.pop(task_id, None)
        if watcher and watcher is not asyncio.current_task():
            watcher.cancel()

    async def _watch(self, task_id: str) -> None:
        # Clients need not keep polling. Release capacity on completion, suspend,
        # expiry or loss of the task, and attempt cancellation at the run deadline.
        deadline = time.monotonic() + self.cfg.task_timeout
        interval = 0.5
        try:
            while True:
                remaining = deadline - time.monotonic()
                await asyncio.sleep(min(interval, max(0, remaining)))
                interval = min(5, interval * 2)
                expired = time.monotonic() >= deadline
                try:
                    timeout = self.cfg.request_timeout
                    if not expired:
                        timeout = min(timeout, max(0, deadline - time.monotonic()))
                    async with asyncio.timeout(timeout):
                        reply = await self.upstream.snapshot(task_id)
                        if expired and reply.status.state in RUNNING:
                            reply = await self.upstream.cancel(task_id)
                    if reply.status.state not in RUNNING:
                        await self._finished(reply)
                        return
                except TaskNotFoundError:
                    return
                except Exception as exc:
                    log.warning("Task supervision failed (%s)", type(exc).__name__)
                if expired:
                    return
        finally:
            if self._active.get(task_id) is asyncio.current_task():
                del self._active[task_id]

    def _finish(self, task: asyncio.Task[Result]) -> None:
        self._pending.discard(task)
        # Observe exceptions even if the originating HTTP request disconnected.
        if not task.cancelled():
            task.exception()

    async def submit(
        self, key: str | None, digest: bytes, operation: Callable[[], Coroutine[Any, Any, Result]]
    ) -> Result:
        now = time.monotonic()
        self._requests = {
            k: v for k, v in self._requests.items() if v.expires > now or not v.operation.done()
        }
        if key and (record := self._requests.get(key)):
            if record.digest != digest:
                raise BridgeError("request_id already used for a different submission")
            return await asyncio.shield(record.operation)
        while self._recent and self._recent[0] <= now - 60:
            self._recent.popleft()
        if len(self._recent) >= self.cfg.rate_limit:
            raise BridgeError("Submission rate limit reached. Try again later.")
        # A completed submission can still be queued for its done callback.
        # Its worker already has a slot in _active. Never charge it twice.
        pending = sum(not task.done() for task in self._pending)
        if pending + len(self._active) >= self.cfg.max_concurrent:
            raise BridgeError("Agent is busy. Try again after a running task completes.")
        if key and len(self._requests) >= 10000:
            raise BridgeError("Request cache full. Try again later.")
        self._recent.append(now)
        task = asyncio.create_task(operation())
        self._pending.add(task)
        task.add_done_callback(self._finish)
        if key:
            self._requests[key] = Entry(digest, task, now + self.cfg.request_ttl)
        # An HTTP disconnect must not cause a second submission on retry.
        return await asyncio.shield(task)

    async def close(self) -> None:
        jobs = [*self._pending, *self._active.values()]
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
