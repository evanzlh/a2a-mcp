"""Delegate one turn per task. A caller disconnect never cancels the worker."""

import asyncio
import hashlib
import json
from contextlib import suppress

from .acp_backend import AcpBackend, Turn
from .config import Settings
from .files.exchange import FileRef, Transfers
from .files.store import FileStore
from .limits import BridgeError, Limits, Result


class Bridge:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.limits = Limits(cfg)
        self.transfers = Transfers(FileStore(cfg)) if cfg.file_mode != "off" else None
        self.backend = AcpBackend(cfg)
        self.jobs: set[asyncio.Task[None]] = set()
        if self.transfers:
            self.jobs.add(asyncio.create_task(self.transfers.store.cleanup()))

    async def close(self) -> None:
        await self.limits.close()
        await self.backend.close()
        for job in self.jobs:
            job.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)

    async def _watch(self, turn: Turn, request_id: str | None) -> None:
        try:
            async with asyncio.timeout_at(turn.started_at + turn.timeout_seconds):
                await turn.done.wait()
        except TimeoutError:
            await self.backend.cancel(turn, "timeout")
        self.limits.retain(request_id, turn.expires)
        # Seal the upload even if the client never asks for a result.
        if self.transfers:
            await self.snapshot(turn)

    async def snapshot(self, turn: Turn) -> Result:
        """Include published files for both regular tools and native MCP tasks."""
        result = turn.snapshot()
        if self.transfers and turn.accepts_files and turn.done.is_set():
            try:
                await self.transfers.attach(result)
            except OSError:
                result["file_warnings"] = ["File exchange unavailable. Check server storage."]
        return result

    async def send(
        self,
        message: str,
        context_id: str | None = None,
        request_id: str | None = None,
        files: list[FileRef] | None = None,
        accept_files: bool = False,
        timeout_seconds: float | None = None,
    ) -> Result:
        if not message.strip():
            raise BridgeError("message cannot be blank")
        timeout = self.cfg.task_timeout if timeout_seconds is None else timeout_seconds
        if isinstance(timeout, bool) or not 0 < timeout <= self.cfg.max_task_timeout:
            raise BridgeError(
                f"timeout_seconds must be positive and at most {self.cfg.max_task_timeout:g}"
            )
        # The same effective deadline is a retry, even if the default was explicit.
        timeout = float(timeout)
        attachments = files or []
        if self.transfers:
            attachments = self.transfers.provider_inputs(attachments)
        elif attachments or accept_files:
            raise BridgeError("File exchange is disabled on this instance")
        payload = json.dumps(
            [
                message,
                context_id,
                [file.model_dump() for file in attachments],
                accept_files,
                timeout,
            ],
            sort_keys=True,
        )
        digest = hashlib.sha256(payload.encode()).digest()

        async def submit() -> Result:
            if self.transfers and (attachments or accept_files):
                store = self.transfers.store
                ex = store.new_exchange(accept_files)
                try:
                    prompt = await self.transfers.prepare(message, attachments, ex)
                    turn = self.backend.send(prompt, context_id, timeout)
                except BaseException:
                    store.discard(ex)
                    raise
                # Task IDs are process-local. Associate the exchange in memory,
                # with no fallible I/O after the worker has accepted the prompt.
                ex.task = turn.task_id
                turn.accepts_files = accept_files
            else:
                turn = self.backend.send(message, context_id, timeout)
            self.limits.retain(request_id, float("inf"))
            watcher = asyncio.create_task(self._watch(turn, request_id))
            self.jobs.add(watcher)
            watcher.add_done_callback(self.jobs.discard)
            return turn.snapshot()

        return await self.limits.submit(request_id, digest, self.backend.active, submit)

    async def get(self, task_id: str, wait_seconds: int = 0) -> Result:
        turn = self.backend.find(task_id)
        if wait_seconds and not turn.done.is_set():
            with suppress(TimeoutError):
                async with asyncio.timeout(wait_seconds):
                    await turn.done.wait()
        return await self.snapshot(turn)

    async def cancel(self, task_id: str) -> Result:
        turn = self.backend.find(task_id)
        await self.backend.cancel(turn, "client_request")
        return await self.snapshot(turn)
