"""Command line entry point. Credentials come only from the environment."""

import argparse
import asyncio
import logging
import os
import re
import shutil
import signal
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import get_args

import uvicorn
from a2a.utils.errors import A2AError
from httpx import HTTPError

from . import __version__
from .config import Settings
from .local import DRIVERS, AcpAgent, LocalAgent, PermissionMode
from .server import application
from .tunnel import TunnelError, supervise


def byte_count(value: str) -> int:
    match = re.fullmatch(r"(\d+)([KMGT]?)I?B?", value.upper())
    if not match:
        raise argparse.ArgumentTypeError("Use bytes or a size such as 128MB")
    return int(match[1]) << (10 * " KMGT".index(match[2] or " "))


def read_instructions(value: str) -> str:
    """Snapshot only the Markdown file explicitly selected by the operator."""
    try:
        path = Path(value).expanduser()
        if not path.is_file():
            raise argparse.ArgumentTypeError(f"Expected a regular file: {path}")
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise argparse.ArgumentTypeError(f"Expected UTF-8 Markdown: {value}") from exc
    except (OSError, RuntimeError) as exc:
        raise argparse.ArgumentTypeError(f"Cannot read {value}: {exc}") from exc
    if not text.strip() or "\x00" in text:
        raise argparse.ArgumentTypeError(f"Expected non-empty Markdown text: {value}")
    return text


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Expected a positive integer")
    return number


def parse_args(argv: list[str] | None = None) -> Settings:
    parser = argparse.ArgumentParser(
        prog="a2a-mcp",
        description="Expose one local agent or an existing A2A server at /mcp.",
        usage="%(prog)s (AGENT | --acp COMMAND | --url URL) [options] [-- AGENT_OPTIONS...]",
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples:
  a2a-mcp codex --port 8011 --cwd ./project
  a2a-mcp codex --port 8011 --ssh-reverse user@server --ssh-remote-port 18011
  a2a-mcp codex --description "Review code" --instructions ./AGENT.md
  a2a-mcp claude --port 8010 -- --model sonnet
  a2a-mcp dsh --port 8013 --model deepseek-v4-flash
  a2a-mcp codebuddy --port 8014
  a2a-mcp --acp codex-acp --port 8011
  a2a-mcp --acp agy --port 8012 -- acp
  a2a-mcp --acp dsh --port 8013 -- --profile acp
  a2a-mcp --url http://127.0.0.1:9011 --port 8011

YOLO is available for codex, claude, antigravity, omp, dsh and codebuddy.
CodeBuddy requires CODEBUDDY_IS_SANDBOX=1 in an isolated environment.
With --acp, YOLO selects allow_once for permission requests only.
Use --acp-mode to set the harness session mode explicitly.

Pass native CLI options after --. For dsh use the SDK options above.
Use MCP_AUTH_TOKEN for inbound access and A2A_AUTH_TOKEN for an external
upstream only.""",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("agent", nargs="?", choices=tuple(DRIVERS), help="Managed local agent")
    source.add_argument("--url", help="Existing A2A base URL or full Agent Card JSON URL")
    source.add_argument(
        "--acp",
        metavar="COMMAND",
        help="Experimental ACP stdio executable. Pass its arguments after --.",
    )
    local = parser.add_argument_group("managed local agent")
    local.add_argument("--acp-mode", help="Require this ACP session mode before any prompt")
    local.add_argument(
        "--cwd", type=Path, help="Agent working directory (default: current directory)"
    )
    local.add_argument("--executable", help="Agent executable path or command name")
    local.add_argument("--name", help="Agent Card name (default: product and directory)")
    permissions = local.add_mutually_exclusive_group()
    permissions.add_argument(
        "--permission-mode",
        choices=get_args(PermissionMode),
        help="Keep the agent's own settings (default) or skip tool approvals for all "
        "callers (yolo). Codex and DSH also disable their sandbox. Use only in isolation.",
    )
    permissions.add_argument(
        "--yolo",
        dest="permission_mode",
        action="store_const",
        const="yolo",
        help="Alias for --permission-mode yolo",
    )
    sdk = parser.add_argument_group("DeepSeek Harness SDK (dsh only, requires a2a-mcp[dsh])")
    sdk_arguments = (
        sdk.add_argument("--model", help="Harness model ID"),
        sdk.add_argument("--provider", help="Harness model provider"),
        sdk.add_argument("--profile", help="Harness profile (default: sdk)"),
        sdk.add_argument("--dsh-home", help="Override the Harness state directory"),
        sdk.add_argument("--reasoning-effort", help="Model reasoning effort"),
        sdk.add_argument("--max-tokens", type=positive_int, help="Maximum output tokens"),
        sdk.add_argument(
            "--startup-timeout", type=positive_int, help="Runtime startup timeout in seconds"
        ),
    )
    parser.add_argument("--rpc-url", help="Override the A2A JSON-RPC endpoint")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--public-url", help="Public HTTP(S) base URL, without /mcp")
    ssh = parser.add_argument_group("optional SSH reverse tunnel")
    ssh.add_argument(
        "--ssh-reverse",
        metavar="[USER@]HOST",
        help="Forward remote loopback to this MCP server via OpenSSH. Requires "
        "MCP_AUTH_TOKEN, a known host key and non-interactive SSH login.",
    )
    ssh.add_argument(
        "--ssh-remote-port",
        type=int,
        metavar="PORT",
        help="Remote MCP listener (default: same as --port). Requires --ssh-reverse.",
    )
    parser.add_argument("--description", help="Override the short tool description")
    parser.add_argument(
        "--instructions",
        type=read_instructions,
        metavar="FILE",
        help="UTF-8 Markdown for callers, read at startup and disclosed only by get_agent_card",
    )
    parser.add_argument("--max-concurrent", type=int, default=8)
    parser.add_argument("--rate-limit", type=int, default=60, help="New submissions per minute")
    parser.add_argument(
        "--request-timeout", type=float, default=30, help="Upstream request timeout in seconds"
    )
    parser.add_argument(
        "--task-timeout",
        type=float,
        default=600,
        help="Attempt cancellation after this many seconds",
    )
    parser.add_argument(
        "--poll-interval", type=float, default=1, help="Fallback interval in seconds"
    )
    parser.add_argument(
        "--request-ttl", type=int, default=3600, help="Seconds to replay a request_id"
    )
    files = parser.add_argument_group("optional file exchange")
    mode = files.add_mutually_exclusive_group()
    mode.add_argument("--file-mode", choices=["off", "http", "shared"], default="off")
    mode.add_argument(
        "--enable-files",
        dest="file_mode",
        action="store_const",
        const="http",
        help="Alias for --file-mode http",
    )
    files.add_argument(
        "--file-dir", type=Path, help="Private storage root (required in shared mode)"
    )
    files.add_argument("--file-ttl", type=int, default=86400, help="File lifetime in seconds")
    files.add_argument("--max-file-size", type=byte_count, default="100MB")
    files.add_argument("--storage-limit", type=byte_count, default="1GB")
    files.add_argument(
        "--native-files", action="store_true", help="Send HTTP inputs as A2A URL Parts"
    )
    values = sys.argv[1:] if argv is None else argv
    separator = values.index("--") if "--" in values else len(values)
    args = vars(parser.parse_args(values[:separator]))
    kind = args.pop("agent")
    acp = args.pop("acp")
    acp_mode = args.pop("acp_mode")
    if acp_mode is not None and (acp is None or not acp_mode.strip()):
        parser.error("--acp-mode requires --acp and a non-empty mode ID")
    cwd = args.pop("cwd")
    executable = args.pop("executable")
    name = args.pop("name")
    permission_mode = args.pop("permission_mode")
    if not kind and acp is None and permission_mode is not None:
        parser.error("--permission-mode and --yolo require a local agent")
    sdk_options = {}
    for option in sdk_arguments:
        value = args.pop(option.dest)
        if value is not None:
            if kind != "dsh":
                parser.error(
                    f"{option.option_strings[0]} requires dsh. Pass native CLI options after --."
                )
            sdk_options[option.dest] = value
    try:
        agent: LocalAgent | AcpAgent | None = None
        if kind or acp is not None:
            if args["rpc_url"]:
                parser.error("--rpc-url requires --url")
            if args["native_files"]:
                parser.error(
                    "--native-files requires --url. Local agents receive file instructions in text."
                )
            if acp is not None:
                if executable is not None:
                    parser.error("Use --acp COMMAND without --executable")
                directory = (cwd or Path.cwd()).expanduser().resolve()
                if not directory.is_dir():
                    parser.error(f"--cwd is not a directory: {directory}")
                path = shutil.which(os.path.expanduser(acp))
                if not path:
                    parser.error(f"ACP executable not found: {acp}")
                agent = AcpAgent(
                    directory,
                    (os.path.abspath(path), *values[separator + 1 :]),
                    name or f"{Path(path).name} ({directory.name})",
                    permission_mode or "default",
                    acp_mode,
                )
            else:
                agent = LocalAgent.from_args(
                    parser,
                    kind,
                    cwd,
                    executable,
                    name,
                    values[separator + 1 :],
                    sdk_options,
                    permission_mode=permission_mode or "default",
                )
            args["url"] = agent.url
        elif any(value is not None for value in (cwd, executable, name)) or separator < len(values):
            parser.error("--cwd, --executable, --name and native arguments require a local agent")
        return Settings(
            **args,
            agent=agent,
            mcp_token=os.getenv("MCP_AUTH_TOKEN"),
            a2a_token=None if agent else os.getenv("A2A_AUTH_TOKEN"),
        )
    except ValueError as exc:
        parser.error(str(exc))


class _ManagedServer(uvicorn.Server):
    tunnel: Settings | None = None
    tunnel_error: TunnelError | None = None

    async def _forward(self, cfg: Settings) -> None:
        try:
            await supervise(cfg)
        except TunnelError as exc:
            self.tunnel_error = exc
        finally:
            self.should_exit = True

    async def main_loop(self) -> None:
        # Uvicorn enters this loop only after the HTTP listener has bound.
        if self.tunnel is None:
            await super().main_loop()
            return
        async with asyncio.TaskGroup() as group:
            worker = group.create_task(self._forward(self.tunnel))
            await super().main_loop()
            worker.cancel()

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        # Uvicorn normally re-raises SIGTERM before the outer application context
        # can close a managed adapter. Restore handlers without re-raising here.
        with ExitStack() as stack:
            signals = [signal.SIGINT, signal.SIGTERM]
            if hasattr(signal, "SIGHUP") and signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
                signals.append(signal.SIGHUP)
            for sig in signals:
                previous = signal.signal(sig, self.handle_exit)
                stack.callback(signal.signal, sig, previous)
            yield


async def run(cfg: Settings) -> None:
    if cfg.agent and cfg.agent.permission_mode == "yolo":
        logging.warning(
            "YOLO enabled for %s. All MCP callers can run tools without approval under "
            "the server account.%s",
            cfg.agent.kind,
            " The agent sandbox is disabled." if cfg.agent.kind in {"codex", "dsh"} else "",
        )
    async with application(cfg) as app:
        server_type = _ManagedServer if cfg.agent or cfg.ssh_reverse else uvicorn.Server
        server = server_type(
            uvicorn.Config(
                app,
                host=cfg.host,
                port=cfg.port,
                access_log=False,
                ws="none",
                proxy_headers=False,
                timeout_graceful_shutdown=2 if cfg.agent else 10,
            )
        )
        if cfg.agent:
            print(f"Local agent: {cfg.agent.name} in {cfg.agent.cwd}", file=sys.stderr)
        if cfg.ssh_reverse and isinstance(server, _ManagedServer):
            server.tunnel = cfg
        print(f"MCP endpoint: {cfg.base_url}/mcp", file=sys.stderr, flush=True)
        await server.serve()
        if isinstance(server, _ManagedServer) and server.tunnel_error:
            raise SystemExit(f"SSH tunnel failed: {server.tunnel_error}")
        if not server.started:
            raise SystemExit(1)


def main() -> None:
    cfg = parse_args()
    logging.basicConfig(level=logging.WARNING)
    try:
        asyncio.run(run(cfg))
    except KeyboardInterrupt:
        return
    except (OSError, ValueError, TimeoutError, A2AError, HTTPError) as exc:
        if cfg.agent:
            raise SystemExit(f"Could not start local {cfg.agent.kind}: {exc}") from None
        raise SystemExit(
            f"Startup failed ({type(exc).__name__}). Check the A2A URL, Agent Card, "
            "JSON-RPC support and credentials."
        ) from None
