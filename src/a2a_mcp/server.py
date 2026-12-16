"""One Streamable HTTP MCP endpoint for one upstream Agent Card."""

import json
import secrets
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import Annotated, Any
from urllib.parse import urlsplit

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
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
from .local import AcpAgent
from .upstream import connect

Identifier = Annotated[str, Field(min_length=1, max_length=512, pattern=r"^\S+$")]
Wait = Annotated[
    int, Field(ge=0, le=300, description="Wait up to this many seconds. Zero polls once.")
]
TaskResult = Annotated[CallToolResult, Result]
ToolContext = Context[Any, Request]


class Access:
    """Authenticate requests before MCP dispatch, without buffering response streams."""

    def __init__(self, app: ASGIApp, cfg: Settings) -> None:
        self.app = app
        self.token = cfg.mcp_token
        base = urlsplit(cfg.base_url)
        self.hosts = {base.netloc, f"{cfg.host}:{cfg.port}"}
        self.hosts.update(f"{host}:{cfg.port}" for host in ("localhost", "127.0.0.1", "[::1]"))
        self.wildcard = cfg.host in ("0.0.0.0", "::") and not cfg.public_url
        self.origins = {f"{base.scheme}://{base.netloc}"}
        self.origins.update(f"http://{host}" for host in self.hosts if base.scheme == "http")
        self.hosts.update(cfg.ssh_hosts)
        self.origins.update(f"http://{host}" for host in cfg.ssh_hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            if not self.wildcard and headers.get("host", "") not in self.hosts:
                await JSONResponse({"error": "Invalid host"}, status_code=421)(scope, receive, send)
                return
            if "origin" in headers and headers["origin"] not in self.origins:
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


def _has_repeated_reply(result: Result) -> bool:
    """Local CLI adapters can mirror the final message in one text artifact."""
    artifacts = result.get("artifacts")
    if not result.get("message") or not artifacts or len(artifacts) != 1:
        return False
    artifact = artifacts[0]
    if artifact.get("name", "response") != "response" or artifact.keys() - {
        "name",
        "parts",
        "artifactId",
    }:
        return False
    parts = artifact.get("parts", [])
    return all(part.keys() == {"text"} for part in parts) and (
        "".join(part["text"] for part in parts) == result["message"]
    )


def make_server(bridge: Bridge) -> MCPServer[Any]:
    profile = AgentProfile.from_card(bridge.upstream.card, bridge.cfg)
    summary = profile.summary
    markdown = bridge.cfg.instructions or profile.markdown()
    server: MCPServer[Any] = MCPServer(
        name=profile.name,
        version=__version__,
        instructions=f"{summary}\nDelegate with send_message. Use get_agent_card for details.",
    )

    def client_url(ctx: ToolContext) -> str:
        request = ctx.request_context.request
        return bridge.cfg.client_url(request.headers.get("host", "") if request else "")

    async def task_reply(ctx: ToolContext, operation: Awaitable[Result]) -> CallToolResult:
        try:
            result = await operation
        except BridgeError as exc:
            raise ToolError(str(exc)) from None
        if bridge.transfers:
            result = bridge.transfers.client_result(result, client_url(ctx))
        # Text-only clients need one copy of the answer. Keep the full structured
        # result (including the artifact ID) for programmatic consumers.
        visible = result
        if bridge.cfg.agent and _has_repeated_reply(result):
            visible = {k: v for k, v in result.items() if k != "artifacts"}
        text = json.dumps(visible, ensure_ascii=False, separators=(",", ":"))
        return CallToolResult(content=[TextContent(text=text)], structured_content=result)

    # Clients can preload just this zero-argument tool as a compact capability index.
    card_description = summary
    if bridge.transfers:
        card_description += " Supports file inputs and outputs via managed file exchange."

    @server.tool(
        description=f"{card_description}\nRead the Markdown guide if needed. Delegate via send_message.",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    )
    async def get_agent_card() -> Annotated[CallToolResult, AgentProfile]:
        return CallToolResult(
            content=[TextContent(text=markdown)],
            structured_content=profile.model_dump(exclude_none=True),
        )

    acp = isinstance(bridge.cfg.agent, AcpAgent)
    follow_up = (
        "Use context_id for follow-ups while the session is live. Always omit task_id."
        if acp
        else "Use context_id for follow-ups, task_id to answer input_required."
    )
    send_description = (
        f"{summary}\nDelegate a task. See get_agent_card for details. "
        f"Omit context_id and task_id to start. {follow_up} "
        "Use a unique request_id per submission and reuse it only on retry. "
        "For submitted or working, call get_task with wait_seconds=30."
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
                return store.prepare(filename, size, client_url(ctx))
            except BridgeError as exc:
                raise ToolError(str(exc)) from None

        @server.tool(
            name="send_message",
            description=send_description
            + " For each local file, call prepare_upload, use HTTP PUT, then pass the file "
            "reference in files. Do not inline large file contents or send local filesystem "
            "paths. If upload fails, report it without pasting the file. "
            "Set accept_files=true when requesting file deliverables.",
        )
        async def send_with_files(
            ctx: ToolContext,
            message: Annotated[str, Field(min_length=1)],
            context_id: Identifier | None = None,
            task_id: Identifier | None = None,
            request_id: Identifier | None = None,
            files: Annotated[list[FileRef], Field(max_length=64)] | None = None,
            accept_files: bool = False,
        ) -> TaskResult:
            return await task_reply(
                ctx, bridge.send(message, context_id, task_id, request_id, files, accept_files)
            )
    else:

        @server.tool(description=send_description)
        async def send_message(
            ctx: ToolContext,
            message: Annotated[str, Field(min_length=1)],
            context_id: Identifier | None = None,
            task_id: Identifier | None = None,
            request_id: Identifier | None = None,
        ) -> TaskResult:
            return await task_reply(ctx, bridge.send(message, context_id, task_id, request_id))

    @server.tool(
        description=(
            "Get task status and results. Wait until completion, failure, cancellation or required "
            "input. A wait timeout does not cancel the task. Repeat if submitted or working."
            + (
                " While working, message may summarize recent tool activity. "
                "permission_denied=true means at least one tool request was denied."
                if acp
                else ""
            )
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
    async with connect(cfg) as upstream:
        bridge = Bridge(upstream)
        try:
            yield make_app(bridge)
        finally:
            await bridge.close()
