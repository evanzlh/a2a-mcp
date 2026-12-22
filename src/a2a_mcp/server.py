"""One Streamable HTTP MCP endpoint for one ACP worker command."""

import secrets
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import Annotated, Any, TypeAlias
from urllib.parse import urlsplit

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, InputRequiredResult, TextContent, Tool, ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .bridge import Bridge
from .card import AgentProfile
from .config import Settings
from .files.exchange import FileRef
from .files.routes import FileRoutes
from .limits import BridgeError, Result
from .mcp_tasks import MCPTasks, client_url, tool_result

Identifier = Annotated[str, Field(min_length=1, max_length=512, pattern=r"^\S+$")]
TaskMessage = Annotated[
    str,
    Field(
        min_length=1,
        description=(
            "State the delegated task, relevant context, constraints and expected outcome. "
            "Match the depth of investigation to the request."
        ),
    ),
]
Wait = Annotated[
    int,
    Field(
        ge=0,
        le=300,
        description=(
            "Maximum seconds per call. Zero returns immediately. "
            "Prefer 10–30 seconds for interactive tasks. Longer waits suit unattended tasks."
        ),
    ),
]
TaskResult = Annotated[CallToolResult, Result]
ToolContext = Context[Any, Request]


def _authorities(host: str, port: int | None, scheme: str) -> set[str]:
    """Browsers and proxies may omit the default port in Host and Origin."""
    host = f"[{host.lower()}]" if ":" in host else host.lower()
    default = 443 if scheme == "https" else 80
    if port is None or port == default:
        return {host, f"{host}:{default}"}
    return {f"{host}:{port}"}


class Access:
    """Authenticate requests before MCP dispatch, without buffering response streams."""

    def __init__(self, app: ASGIApp, cfg: Settings) -> None:
        self.app = app
        self.token = cfg.mcp_token
        base = urlsplit(cfg.base_url)
        assert base.hostname is not None
        public = _authorities(base.hostname, base.port, base.scheme)
        self.hosts = public.copy()
        for host in (cfg.host, "localhost", "127.0.0.1", "::1"):
            self.hosts.update(_authorities(host, cfg.port, "http"))
        self.wildcard = cfg.host in ("0.0.0.0", "::") and not cfg.public_url
        self.origins = {f"{base.scheme}://{host}" for host in public}
        if base.scheme == "http":
            self.origins.update(f"http://{host}" for host in self.hosts)
        self.hosts.update(cfg.ssh_hosts)
        self.origins.update(f"http://{host}" for host in cfg.ssh_hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            if not self.wildcard and headers.get("host", "").lower() not in self.hosts:
                await JSONResponse({"error": "Invalid host"}, status_code=421)(scope, receive, send)
                return
            if "origin" in headers and headers["origin"].lower() not in self.origins:
                await JSONResponse({"error": "Invalid origin"}, status_code=403)(
                    scope, receive, send
                )
                return
            if self.token and not scope["path"].startswith("/files/"):
                scheme, _, value = headers.get("authorization", "").partition(" ")
                if scheme.lower() != "bearer" or not secrets.compare_digest(
                    value.encode(), self.token.encode()
                ):
                    response = JSONResponse(
                        {"error": "Unauthorized"},
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)


class _BridgeServer(MCPServer[Any]):
    """Keep the advertised argument names and the accepted wire format in sync."""

    async def list_tools(self) -> list[Tool]:
        tools = await super().list_tools()
        for tool in tools:
            tool.input_schema["additionalProperties"] = False
        return tools

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None
    ) -> CallToolResult | InputRequiredResult:
        # The SDK otherwise drops extra keys, turning e.g. a legacy task_id
        # follow-up into an unrelated, potentially side-effecting new task.
        tool = next((t for t in await self.list_tools() if t.name == name), None)
        if tool and arguments.keys() - tool.input_schema["properties"].keys():
            if name == "send_message" and "task_id" in arguments:
                raise ToolError(
                    "Use context_id for follow-ups. task_id is for get_task or cancel_task."
                )
            raise ToolError("Unknown tool argument. Check the current tool schema.")
        # The SDK pre-parses JSON strings on optional fields. A literal "null"
        # must never silently erase a conversation ID or a deduplication key.
        for key in ("context_id", "request_id"):
            value = arguments.get(key)
            if isinstance(value, str) and value.strip() == "null":
                raise ToolError(f"Invalid {key}. Omit the field if not needed.")
        return await super().call_tool(name, arguments, context)


def _send_description(profile: AgentProfile, *, files: bool, native: bool) -> str:
    tracking = (
        "Let the client track native MCP tasks. "
        "If the tool returns task_id with status working, poll get_task until it finishes."
        if native
        else "While working, poll get_task."
    )
    description = (
        f"{profile.summary}\nDelegate a task. Preserve the user's intent, scope and constraints. "
        "Avoid unrequested investigations, changes or deliverables. "
        "For information requests, ask the worker to stay read-only by default. "
        "See get_agent_card for details. "
        "Omit context_id to start. Use the returned context_id for follow-ups. "
        "Use a unique request_id per submission and reuse it only on retry. "
        f"{profile.limits.guidance} {tracking} "
        "For interactive tasks, prefer wait_seconds=30 or less."
    )
    if files:
        description += (
            " For each local file, call prepare_upload, use HTTP PUT, then pass the file "
            "reference in files. Do not inline large file contents or send local filesystem "
            "paths. If upload fails, report it without pasting the file. "
            "Set accept_files=true when requesting file deliverables."
        )
    return description


def make_server(bridge: Bridge) -> MCPServer[Any]:
    profile = AgentProfile.from_settings(bridge.cfg)
    summary = profile.summary
    markdown = profile.markdown()
    TaskTimeout: TypeAlias = Annotated[
        float,
        Field(
            strict=True,
            gt=0,
            le=bridge.cfg.max_task_timeout,
            description="Execution limit in seconds for this task only. Omit for the server default.",
        ),
    ]
    files_enabled = bridge.transfers is not None
    send_description = _send_description(profile, files=files_enabled, native=False)
    tasks = MCPTasks(bridge, _send_description(profile, files=files_enabled, native=True))
    server = _BridgeServer(
        name=profile.name,
        version=__version__,
        extensions=[tasks],
        instructions=f"{summary}\nDelegate with send_message. Use get_agent_card for details.",
    )
    server.middleware.append(tasks.middleware)

    async def task_reply(ctx: ToolContext, operation: Awaitable[Result]) -> CallToolResult:
        try:
            result = await operation
        except BridgeError as exc:
            raise ToolError(str(exc)) from None
        return tool_result(bridge, ctx.request_context, result)

    # Clients can preload just this zero-argument tool as a compact capability index.
    card_description = summary
    if bridge.transfers:
        card_description += " Supports file inputs and outputs via managed file exchange."

    @server.tool(
        description=(
            f"{card_description}\nRead the Markdown guide and task limits if needed. "
            "Delegate via send_message with optional timeout_seconds."
        ),
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def get_agent_card() -> Annotated[CallToolResult, AgentProfile]:
        return CallToolResult(
            content=[TextContent(text=markdown)],
            structured_content=profile.model_dump(exclude_none=True),
        )

    if bridge.transfers:
        store = bridge.transfers.store

        @server.tool(
            description=(
                "Prepare one upload using the filename without directories. "
                "The returned URLs are temporary access credentials."
            )
        )
        async def prepare_upload(
            ctx: ToolContext, filename: str, size: Annotated[int, Field(ge=0)] | None = None
        ) -> Result:
            try:
                return store.prepare(filename, size, client_url(bridge, ctx.request_context))
            except BridgeError as exc:
                raise ToolError(str(exc)) from None

        @server.tool(name="send_message", description=send_description)
        async def send_with_files(
            ctx: ToolContext,
            message: TaskMessage,
            context_id: Identifier | None = None,
            request_id: Identifier | None = None,
            files: Annotated[list[FileRef], Field(max_length=64)] | None = None,
            accept_files: bool = False,
            timeout_seconds: TaskTimeout = bridge.cfg.task_timeout,
        ) -> TaskResult:
            return await task_reply(
                ctx,
                bridge.send(message, context_id, request_id, files, accept_files, timeout_seconds),
            )
    else:

        @server.tool(description=send_description)
        async def send_message(
            ctx: ToolContext,
            message: TaskMessage,
            context_id: Identifier | None = None,
            request_id: Identifier | None = None,
            timeout_seconds: TaskTimeout = bridge.cfg.task_timeout,
        ) -> TaskResult:
            return await task_reply(
                ctx, bridge.send(message, context_id, request_id, timeout_seconds=timeout_seconds)
            )

    @server.tool(
        description=(
            "Get task status or wait for completion, failure or cancellation. "
            "A wait timeout does not cancel the task. Repeat while working. "
            "Prefer waits of 30 seconds or less when checking for user input. "
            "Compare elapsed_seconds with timeout_seconds. If canceled, check cancel_reason. "
            "While working, message may summarize tool activity. Optional progress.text is "
            "the latest worker update or active plan step, with progress.updated_at in UTC. "
            "Updates are provisional and do not end the wait. "
            "For interactive tasks, briefly relay new, substantive updates from progress.text "
            "to the user before polling again. Avoid repeating unchanged updates or reporting "
            "routine tool activity. "
            "permission_denied=true means at least one tool request was denied."
        ),
        annotations=ToolAnnotations(read_only_hint=True),
    )
    async def get_task(ctx: ToolContext, task_id: Identifier, wait_seconds: Wait = 0) -> TaskResult:
        return await task_reply(ctx, bridge.get(task_id, wait_seconds))

    @server.tool(description="Request cancellation of the remote task. Check its returned status.")
    async def cancel_task(ctx: ToolContext, task_id: Identifier) -> TaskResult:
        return await task_reply(ctx, bridge.cancel(task_id))

    return server


def make_app(bridge: Bridge) -> Starlette:
    # Access validates the externally advertised Host and Origin for every route.
    app = make_server(bridge).streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    if bridge.transfers:
        FileRoutes(bridge.transfers.store).install(app)
    app.add_middleware(Access, cfg=bridge.cfg)
    return app


@asynccontextmanager
async def application(cfg: Settings) -> AsyncIterator[Starlette]:
    bridge = Bridge(cfg)
    try:
        yield make_app(bridge)
    finally:
        await bridge.close()
