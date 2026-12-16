"""Per-process admission control and bounded request replay."""

import asyncio
import time
from collections import deque
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from .config import Settings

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

    def __init__(self, cfg: Settings) -> None:
        self.cfg = cfg
        self._recent: deque[float] = deque()
        self._requests: dict[str, Entry] = {}
        self._pending: set[asyncio.Task[Result]] = set()

    def _finish(self, key: str | None, task: asyncio.Task[Result]) -> None:
        self._pending.discard(task)
        # Observe exceptions even if the originating HTTP request disconnected.
        error = None if task.cancelled() else task.exception()
        # A rejected submission has no worker or task ID. Do not replay a
        # transient error after the context frees up or an upload finishes.
        if key and isinstance(error, BridgeError):
            record = self._requests.get(key)
            if record and record.operation is task:
                del self._requests[key]

    def retain(self, key: str | None, expires: float) -> None:
        if key and key in self._requests:
            self._requests[key].expires = expires

    async def submit(
        self,
        key: str | None,
        digest: bytes,
        active: int,
        operation: Callable[[], Coroutine[Any, Any, Result]],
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
        # Its worker already has an active slot. Never charge it twice.
        pending = sum(not task.done() for task in self._pending)
        if pending + active >= self.cfg.max_concurrent:
            raise BridgeError("Agent is busy. Try again after a running task completes.")
        if key and len(self._requests) >= 10000:
            raise BridgeError("Request cache full. Try again later.")
        self._recent.append(now)
        task = asyncio.create_task(operation())
        self._pending.add(task)
        task.add_done_callback(lambda done: self._finish(key, done))
        if key:
            self._requests[key] = Entry(digest, task, now + self.cfg.request_ttl)
        # An HTTP disconnect must not cause a second submission on retry.
        return await asyncio.shield(task)

    async def close(self) -> None:
        jobs = list(self._pending)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
