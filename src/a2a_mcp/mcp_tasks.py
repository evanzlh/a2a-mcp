"""Adapt the existing ACP turns to the 2026-07-28 MCP Tasks extension."""

import json
import math
from typing import Any

from mcp import MCPError
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import Extension, MethodBinding, require_client_extension
from mcp.types import (
    HEADER_MISMATCH,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    CallToolRequestParams,
    CallToolResult,
    InputResponses,
    RequestParams,
    TextContent,
)
from starlette.requests import Request

from .acp_backend import Turn
from .bridge import Bridge
from .limits import BridgeError, Result

_VERSIONS = frozenset({"2026-07-28"})
RequestContext = ServerRequestContext[Any, Request]


class _TaskParams(RequestParams):
    task_id: str


class _UpdateParams(_TaskParams):
    input_responses: InputResponses


_METHODS: dict[str, type[_TaskParams]] = {
    "tasks/get": _TaskParams,
    "tasks/cancel": _TaskParams,
    "tasks/update": _UpdateParams,
}


def client_url(bridge: Bridge, ctx: RequestContext) -> str:
    host = ctx.request.headers.get("host", "") if ctx.request else ""
    return bridge.cfg.client_url(host)


def tool_result(
    bridge: Bridge, ctx: RequestContext, result: Result, *, error: bool = False
) -> CallToolResult:
    """Render file URLs at read time, including when polling through a reverse tunnel."""
    if bridge.transfers:
        result = bridge.transfers.client_result(result, client_url(bridge, ctx))
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    return CallToolResult(
        content=[TextContent(text=text)], structured_content=result, is_error=error
    )


class MCPTasks(Extension):
    identifier = "io.modelcontextprotocol/tasks"

    def __init__(self, bridge: Bridge, native_description: str):
        self.bridge = bridge
        self.native_description = native_description

    def methods(self) -> list[MethodBinding]:
        return [
            MethodBinding(name, params, self._handle, _VERSIONS)
            for name, params in _METHODS.items()
        ]

    def _supports_tasks(self, ctx: RequestContext) -> bool:
        if ctx.protocol_version not in _VERSIONS:
            return False
        caps = ctx.session.client_capabilities
        return caps is not None and self.identifier in (caps.extensions or {})

    async def middleware(self, ctx: RequestContext, call_next: CallNext) -> HandlerResult:
        # The SDK validates params before checking a binding's version. Legacy
        # method probes must still get "method not found", even without a taskId.
        if ctx.method in _METHODS and ctx.protocol_version not in _VERSIONS:
            raise MCPError(code=METHOD_NOT_FOUND, message="Method not found", data=ctx.method)
        result = await call_next(ctx)
        if not isinstance(result, dict):
            return result
        if ctx.method == "initialize":
            # SDK 2.4 also publishes registered extensions on legacy initialize.
            caps = result["capabilities"]
            extensions = caps.get("extensions", {})
            if self.identifier in extensions:
                del extensions[self.identifier]
                if not extensions:
                    del caps["extensions"]
        elif ctx.method == "tools/list" and self._supports_tasks(ctx):
            # Change only this response, never the shared tool definition.
            for tool in result["tools"]:
                if tool["name"] == "send_message":
                    tool["description"] = self.native_description
        return result

    async def intercept_tool_call(
        self, params: CallToolRequestParams, ctx: RequestContext, call_next: CallNext
    ) -> HandlerResult:
        # Always submit through the normal tool, including validation and request_id replay.
        result = await call_next(ctx)
        if params.name != "send_message" or not self._supports_tasks(ctx):
            return result
        if (
            not isinstance(result, CallToolResult)
            or result.is_error
            or not result.structured_content
        ):
            return result
        # A replay returns the original submission snapshot. Read the live turn instead.
        turn = self._find(result.structured_content["task_id"])
        return {"resultType": "task", **self._status(turn)}

    def _find(self, task_id: str) -> Turn:
        try:
            return self.bridge.backend.find(task_id)
        except BridgeError as exc:
            raise MCPError(code=INVALID_PARAMS, message=str(exc)) from None

    def _status(self, turn: Turn) -> Result:
        # ttlMs is measured from creation, whereas the bridge retains results from finish.
        duration = turn.timeout_seconds
        if turn.finished_at is not None:
            duration = turn.finished_at - turn.started_at
        updated = turn.updated_at or turn.created_at
        retention = self.bridge.cfg.request_ttl
        status: Result = {
            "taskId": turn.task_id,
            "createdAt": turn.created_at.isoformat().replace("+00:00", "Z"),
            "lastUpdatedAt": updated.isoformat().replace("+00:00", "Z"),
            "ttlMs": math.ceil((duration + retention) * 1000),
            "pollIntervalMs": min(2000, retention * 500),
        }
        if turn.state == "working":
            status["status"] = "working"
            progress = turn.reply.progress
            if progress or turn.message:
                status["statusMessage"] = progress["text"] if progress else turn.message
        elif turn.state == "canceled":
            status.update(status="cancelled", statusMessage=turn.message)
        else:
            # MCP reserves "failed" for JSON-RPC failures. Worker errors are tool results.
            status["status"] = "completed"
        return status

    async def _handle(self, ctx: RequestContext, params: _TaskParams) -> Result:
        require_client_extension(ctx, self.identifier)
        if ctx.request:
            name = ctx.request.headers.get("mcp-name")
            if name is not None and name != params.task_id:
                raise MCPError(code=HEADER_MISMATCH, message="Mcp-Name does not match taskId")
        turn = self._find(params.task_id)
        response: Result = {"resultType": "complete"}
        if ctx.method == "tasks/get":
            response.update(self._status(turn))
            if response["status"] == "completed":
                result = await self.bridge.snapshot(turn)
                reply = tool_result(self.bridge, ctx, result, error=turn.state == "failed")
                response["result"] = reply.model_dump(mode="json", by_alias=True, exclude_none=True)
        elif ctx.method == "tasks/cancel":
            await self.bridge.backend.cancel(turn, "client_request")
        # tasks/update acknowledges unmatched responses. ACP never requests client input.
        return response
