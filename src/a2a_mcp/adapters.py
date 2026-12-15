"""Compatibility for local CLI behavior in a2a-adapter 0.4.9."""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from pathlib import Path
from typing import Any
from uuid import uuid4

from a2a_adapter import (  # type: ignore[import-untyped]
    AdapterMetadata,
    BaseA2AAdapter,
    CancelledByAdapterError,
    UserFacingError,
    load_adapter,
)
from a2a_adapter.base_adapter import StreamEvent, default_state_dir  # type: ignore[import-untyped]
from a2a_adapter.integrations.antigravity import AntigravityAdapter  # type: ignore[import-untyped]
from a2a_adapter.integrations.deepseek_harness import (  # type: ignore[import-untyped]
    DeepSeekHarnessAdapter,
)


class _DeepSeekHarness(DeepSeekHarnessAdapter):  # type: ignore[misc]
    """Apply the bridge's child environment policy to the SDK-owned process."""

    def __init__(
        self, *, env_vars: dict[str, str], permission_mode: str | None = None, **options: Any
    ) -> None:
        super().__init__(**options)
        self.env_vars = dict(env_vars)
        if permission_mode:
            self.env_vars["DSH_PERMISSION_MODE"] = permission_mode

    def _session_key(self, context_id: str | None) -> str:
        # DSH restores saved permissions on resume. Keep default a2a-/a2ah-
        # keys unchanged and put elevated sessions outside both namespaces.
        key: str = super()._session_key(context_id)
        if self.env_vars.get("DSH_PERMISSION_MODE") == "danger-full-access":
            return f"yolo-{key}"
        return key

    def _create_harness(self) -> Any:
        harness = super()._create_harness()
        # The SDK copies its environment overrides into the client at construction.
        # Its lazy child has not started yet. Keep provider settings intact.
        config = harness.client.config
        config.env = {**(config.env or {}), **self.env_vars}
        return harness


class _Antigravity(AntigravityAdapter):  # type: ignore[misc]
    def _handle_stream_line(self, line: str) -> StreamEvent | None:
        event = super()._handle_stream_line(line)
        # agy -p can exit 0 with SUCCESS, an empty reply and denied_actions.
        # Report the denial without forwarding tool arguments or private paths.
        if event is not None and '"denied_actions"' in line:
            envelope = json.loads(line)
            result = envelope.get("result")
            if (
                envelope.get("event") == "result"
                and isinstance(result, dict)
                and result.get("status") == "SUCCESS"
                and result.get("denied_actions")
                and not str(result.get("response") or "").strip()
            ):
                raise UserFacingError(
                    "Antigravity returned no answer after a permission denial. "
                    "Ask the server operator to review the required permissions."
                )
        return event


class _ContextSessions(BaseA2AAdapter):  # type: ignore[misc]
    """Give each A2A context its own durable Pi or omp session.

    Each upstream adapter binds to a single context for its lifetime. Reopen
    that session for each turn so idle conversations do not retain processes.
    """

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__()
        self.config = config
        state = default_state_dir(config["adapter"], config["working_dir"])
        self.root = Path(state) / "contexts"
        self.workers: dict[str, BaseA2AAdapter] = {}
        self.closed = False

    def get_metadata(self) -> AdapterMetadata:
        return AdapterMetadata(
            name=self.config["name"],
            description=self.config["description"],
            skills=self.config["skills"],
            streaming=True,
        )

    async def invoke(self, user_input: str, context_id: str | None = None, **kwargs: Any) -> str:
        return "".join([s async for s in self.stream(user_input, context_id, **kwargs)])

    async def stream(
        self, user_input: str, context_id: str | None = None, **kwargs: Any
    ) -> AsyncIterator[str]:
        context = kwargs.get("context")
        task_id = context.task_id if context else uuid4().hex
        # Context IDs come from callers. Never interpret one as a filesystem path.
        key = hashlib.sha256((context_id or task_id).encode()).hexdigest()
        async with self._get_context_lock(key):
            if self.closed or task_id in self._cancelled_tasks:
                raise CancelledByAdapterError("Task canceled before session startup")
            options = {**self.config, "session_dir": str(self.root / key)}
            if self.config["adapter"] == "pi":
                options["session_id"] = key
            worker = load_adapter(options)
            self.workers[task_id] = worker
            try:
                async with aclosing(worker.stream(user_input, context_id, **kwargs)) as chunks:
                    async for chunk in chunks:
                        yield chunk
            finally:
                try:
                    await worker.close()
                finally:
                    self.workers.pop(task_id, None)

    async def cancel(self, context_id: str | None = None, **kwargs: Any) -> None:
        context = kwargs.get("context")
        worker = self.workers.get(context.task_id) if context else None
        if worker is None:
            # Remember cancellation while a request waits for its context lock.
            await super().cancel(context_id, **kwargs)
        else:
            await worker.cancel(context_id, **kwargs)

    async def close(self) -> None:
        self.closed = True
        await asyncio.gather(*(worker.close() for worker in self.workers.values()))


def local_adapter(config: dict[str, Any]) -> BaseA2AAdapter:
    if config["adapter"] in {"pi", "omp"}:
        return _ContextSessions(config)
    if config["adapter"] == "antigravity":
        return _Antigravity(**{k: v for k, v in config.items() if k != "adapter"})
    if config["adapter"] == "deepseek-harness":
        return _DeepSeekHarness(**{k: v for k, v in config.items() if k != "adapter"})
    return load_adapter(config)
