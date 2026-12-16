"""Protocol-independent tool operations."""

import asyncio
import hashlib
import json

from a2a.types import a2a_pb2 as a2a
from a2a.utils.errors import (
    ContentTypeNotSupportedError,
    InvalidParamsError,
    TaskNotCancelableError,
    TaskNotFoundError,
    UnsupportedOperationError,
)

from .files.exchange import FileRef, Transfers
from .files.store import Exchange, FileStore
from .limits import BridgeError, Limits, Result
from .local import AcpAgent
from .upstream import AuthenticationError, Backend, Reply, render


class Bridge:
    def __init__(self, upstream: Backend) -> None:
        self.upstream = upstream
        self.cfg = upstream.cfg
        self.limits = Limits(upstream, self._finished)
        self.transfers = Transfers(FileStore(self.cfg)) if self.cfg.file_mode != "off" else None
        self.sweeper = (
            asyncio.create_task(self.transfers.store.cleanup()) if self.transfers else None
        )

    async def close(self) -> None:
        await self.limits.close()
        if self.sweeper:
            self.sweeper.cancel()
            await asyncio.gather(self.sweeper, return_exceptions=True)

    async def _finished(self, reply: a2a.Task) -> None:
        # Close provider upload access even when the caller never reads the result.
        if self.transfers and (ex := self.transfers.store.for_task(reply.id)):
            await self.transfers.attach(reply, render(reply), ex)

    async def _result(
        self, reply: Reply, ex: Exchange | None = None, *, submitted: bool = False
    ) -> Result:
        if isinstance(reply, a2a.Task):
            self.limits.observe(reply, submitted=submitted)
            if not ex and self.transfers:
                ex = self.transfers.store.for_task(reply.id)
        result = render(reply)
        if isinstance(self.cfg.agent, AcpAgent) and "permission_denied" in reply.metadata:
            result["permission_denied"] = True
        if self.transfers:
            try:
                await self.transfers.attach(reply, result, ex)
            except OSError:
                result["file_warnings"] = ["File exchange unavailable. Check server storage."]
        return result

    async def send(
        self,
        message: str,
        context_id: str | None = None,
        task_id: str | None = None,
        request_id: str | None = None,
        files: list[FileRef] | None = None,
        accept_files: bool = False,
    ) -> Result:
        if not message.strip():
            raise BridgeError("message cannot be blank")
        attachments = files or []
        if attachments and self.transfers:
            attachments = self.transfers.provider_inputs(attachments)
        if not self.transfers and (attachments or accept_files):
            raise BridgeError("File exchange is disabled on this instance")
        payload = json.dumps(
            [
                message,
                context_id,
                task_id,
                [file.model_dump() for file in attachments],
                accept_files,
            ],
            sort_keys=True,
        )
        digest = hashlib.sha256(payload.encode()).digest()

        async def submit() -> Result:
            ex = None
            if self.transfers:
                parts, ex = await self.transfers.prepare(
                    message, task_id, attachments, accept_files
                )
            else:
                parts = [a2a.Part(text=message)]
            try:
                async with asyncio.timeout(self.cfg.request_timeout):
                    reply = await self.upstream.send(parts, context_id, task_id, request_id)
            except BridgeError:
                raise
            except AuthenticationError as exc:
                raise BridgeError(str(exc)) from None
            except TaskNotFoundError:
                raise BridgeError("Task not found or expired") from None
            except (InvalidParamsError, UnsupportedOperationError, ContentTypeNotSupportedError):
                raise BridgeError(
                    "Upstream rejected this message. Check task, context and input."
                ) from None
            except Exception:
                raise BridgeError(
                    "submission_unknown: no reliable acknowledgement from A2A. "
                    "The task may have started. Do not resubmit with a new request_id."
                ) from None
            return await self._result(reply, ex, submitted=True)

        return await self.limits.submit(request_id, digest, submit)

    async def get(self, task_id: str, wait_seconds: int = 0) -> Result:
        try:
            reply = await self.upstream.get(task_id, wait_seconds)
        except AuthenticationError as exc:
            raise BridgeError(str(exc)) from None
        except TaskNotFoundError:
            self.limits.release(task_id)
            raise BridgeError("Task not found or expired") from None
        except Exception:
            raise BridgeError(
                "Unable to query A2A. Retry get_task using the same task_id."
            ) from None
        return await self._result(reply)

    async def cancel(self, task_id: str) -> Result:
        try:
            async with asyncio.timeout(self.cfg.request_timeout):
                reply = await self.upstream.cancel(task_id)
        except AuthenticationError as exc:
            raise BridgeError(str(exc)) from None
        except TaskNotFoundError:
            self.limits.release(task_id)
            raise BridgeError("Task not found or expired") from None
        except TaskNotCancelableError:
            raise BridgeError(
                "Task cannot be canceled. Check get_task for its current state."
            ) from None
        except Exception:
            raise BridgeError(
                "Cancellation not confirmed. Check get_task before retrying."
            ) from None
        return await self._result(reply)
