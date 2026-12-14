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

from .limits import BridgeError, Limits, Result
from .upstream import Reply, Upstream, render


class Bridge:
    def __init__(self, upstream: Upstream) -> None:
        self.upstream = upstream
        self.cfg = upstream.cfg
        self.limits = Limits(upstream)

    async def close(self) -> None:
        await self.limits.close()

    async def _result(self, reply: Reply, *, submitted: bool = False) -> Result:
        if isinstance(reply, a2a.Task):
            self.limits.observe(reply, submitted=submitted)
        return render(reply)

    async def send(
        self,
        message: str,
        context_id: str | None = None,
        task_id: str | None = None,
        request_id: str | None = None,
    ) -> Result:
        if not message.strip():
            raise BridgeError("message cannot be blank")
        payload = json.dumps([message, context_id, task_id], sort_keys=True)
        digest = hashlib.sha256(payload.encode()).digest()

        async def submit() -> Result:
            parts = [a2a.Part(text=message)]
            try:
                async with asyncio.timeout(self.cfg.request_timeout):
                    reply = await self.upstream.send(parts, context_id, task_id, request_id)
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
            return await self._result(reply, submitted=True)

        return await self.limits.submit(request_id, digest, submit)

    async def get(self, task_id: str, wait_seconds: int = 0) -> Result:
        try:
            reply = await self.upstream.get(task_id, wait_seconds)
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
