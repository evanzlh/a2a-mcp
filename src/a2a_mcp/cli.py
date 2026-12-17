"""Command line entry point. Credentials come only from the environment."""

import argparse
import asyncio
import logging
import os
import re
import signal
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import get_args

import uvicorn

from . import __version__
from .config import (
    DEFAULT_MAX_TASK_TIMEOUT,
    DEFAULT_TASK_TIMEOUT,
    FileMode,
    Settings,
    default_state_dir,
)
from .local import PRESETS, AcpAgent, PermissionMode
from .server import application
from .toml_config import load_config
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


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="a2a-mcp",
        description="Serve one ACP stdio agent over Streamable HTTP MCP at /mcp.",
        usage="%(prog)s [--config FILE] [AGENT | --acp COMMAND] [options] [-- AGENT_OPTIONS...]",
        argument_default=argparse.SUPPRESS,
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples:
  a2a-mcp codex --port 8011 --cwd ./project
  a2a-mcp --config ./worker.toml
  a2a-mcp --config ./worker.toml --port 8012
  a2a-mcp codex --port 8011 --ssh-reverse user@server --ssh-remote-port 18011
  a2a-mcp codex --description "Review code" --instructions ./AGENT.md --system-prompt ./WORKER.md
  a2a-mcp claude --acp-mode default
  a2a-mcp dsh --port 8013
  a2a-mcp --acp agy --port 8012 -- acp

Choose a preset or --acp, or specify agent.type or agent.command in TOML.
Pass extra ACP arguments after -- to replace agent.args. Set MCP_AUTH_TOKEN for inbound access.
Presets select a command only. Install the corresponding ACP executable first.
"""
        + "\n".join(
            f"  {key:14} {item.executable} {' '.join(item.args)}" for key, item in PRESETS.items()
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--config",
        type=Path,
        metavar="FILE",
        help="Read a Worker TOML file. Explicit CLI options take precedence. Relative paths "
        "in TOML use the file's directory.",
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "agent", nargs="?", default=None, choices=tuple(PRESETS), help="ACP command preset"
    )
    source.add_argument(
        "--acp",
        metavar="COMMAND",
        help="Custom ACP stdio executable. Pass its arguments after --.",
    )
    local = parser.add_argument_group("ACP agent")
    local.add_argument("--acp-mode", help="Require this ACP session mode before any prompt")
    local.add_argument(
        "--cwd", type=Path, help="Agent working directory (default: current directory)"
    )
    local.add_argument("--name", help="Agent Card name (default: product and directory)")
    local.add_argument(
        "--system-prompt",
        type=read_instructions,
        metavar="FILE",
        help="Worker instructions from a UTF-8 file. Prefer ACP systemPrompt append. "
        "If unsupported, include them as user text on every turn.",
    )
    local.add_argument(
        "--system-prompt-strict",
        action=argparse.BooleanOptionalAction,
        help="Require native ACP systemPrompt support. Fail before sending the task if absent.",
    )
    permissions = local.add_mutually_exclusive_group()
    permissions.add_argument(
        "--permission-mode",
        choices=get_args(PermissionMode),
        help="Reject ACP approval requests (default) or grant allow_once to all callers "
        "(yolo). Does not change the agent sandbox.",
    )
    permissions.add_argument(
        "--yolo",
        dest="permission_mode",
        action="store_const",
        const="yolo",
        help="Alias for --permission-mode yolo",
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        help="Private session and default file storage root",
    )
    parser.add_argument("--host", help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, help="Listener port (default 9000)")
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
    parser.add_argument("--max-concurrent", type=int)
    parser.add_argument("--rate-limit", type=int, help="New submissions per minute")
    parser.add_argument(
        "--request-timeout", type=float, help="ACP initialization timeout in seconds"
    )
    parser.add_argument(
        "--task-timeout",
        type=float,
        help=f"Execution limit in seconds before cancellation (default {DEFAULT_TASK_TIMEOUT})",
    )
    parser.add_argument(
        "--max-task-timeout",
        type=float,
        help=f"Maximum timeout_seconds for send_message (default {DEFAULT_MAX_TASK_TIMEOUT})",
    )
    parser.add_argument(
        "--request-ttl",
        type=int,
        help="Retention in seconds for results, retries and idle sessions",
    )
    files = parser.add_argument_group("optional file exchange")
    mode = files.add_mutually_exclusive_group()
    mode.add_argument("--file-mode", choices=get_args(FileMode))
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
    files.add_argument("--file-ttl", type=int, help="File lifetime in seconds")
    files.add_argument(
        "--max-file-size",
        type=byte_count,
        help="Maximum size per file (default 500MB)",
    )
    files.add_argument(
        "--storage-limit",
        type=byte_count,
        help="Total managed storage per instance (default 2GB)",
    )
    return parser


def parse_args(argv: list[str] | None = None) -> Settings:
    parser = _parser()
    values = sys.argv[1:] if argv is None else argv
    separator = values.index("--") if "--" in values else len(values)
    cli = vars(parser.parse_args(values[:separator]))
    path = cli.pop("config", None)
    try:
        args = load_config(path) if path is not None else {}
        # An omitted positional needs an explicit None default for argparse choices.
        if cli.get("agent") is None:
            cli.pop("agent", None)
        if "agent" in cli or "acp" in cli:
            args.pop("agent", None)
            args.pop("acp", None)
        args.update(cli)
        if not (args.get("agent") or args.get("acp")):
            parser.error(
                "Specify AGENT or --acp COMMAND, or set agent.type or agent.command in TOML"
            )
        # Read references only after merging so a CLI override replaces either source.
        for field in ("instructions", "system_prompt"):
            filename = args.pop(f"{field}_file", None)
            if filename is not None and field not in args:
                args[field] = read_instructions(str(filename))
        for field in ("max_file_size", "storage_limit"):
            if isinstance(args.get(field), str):
                try:
                    args[field] = byte_count(args[field])
                except argparse.ArgumentTypeError as exc:
                    raise ValueError(f"{path}: files.{field}: {exc}") from None
        extra = args.pop("args", [])
        if separator < len(values):
            extra = values[separator + 1 :]
        agent = AcpAgent.resolve(
            args.pop("agent", None),
            args.pop("acp", None),
            extra,
            args.pop("cwd", None),
            args.pop("name", None),
            args.pop("permission_mode", "default"),
            args.pop("acp_mode", None),
            args.setdefault("state_dir", default_state_dir()),
        )
        return Settings(agent=agent, mcp_token=os.getenv("MCP_AUTH_TOKEN"), **args)
    except (ValueError, OSError, RuntimeError, argparse.ArgumentTypeError) as exc:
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
        # can close ACP workers. Restore handlers without re-raising here.
        with ExitStack() as stack:
            signals = [signal.SIGINT, signal.SIGTERM]
            if hasattr(signal, "SIGHUP") and signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
                signals.append(signal.SIGHUP)
            for sig in signals:
                previous = signal.signal(sig, self.handle_exit)
                stack.callback(signal.signal, sig, previous)
            yield


async def run(cfg: Settings) -> None:
    if cfg.agent.permission_mode == "yolo":
        logging.warning(
            "YOLO enabled for %s. ACP allow_once is granted to all MCP callers. "
            "The agent's own sandbox settings still apply.",
            cfg.agent.name,
        )
    async with application(cfg) as app:
        server = _ManagedServer(
            uvicorn.Config(
                app,
                host=cfg.host,
                port=cfg.port,
                access_log=False,
                ws="none",
                proxy_headers=False,
                timeout_graceful_shutdown=2,
            )
        )
        print(f"Local agent: {cfg.agent.name} in {cfg.agent.cwd}", file=sys.stderr)
        if cfg.ssh_reverse:
            server.tunnel = cfg
        print(f"MCP endpoint: {cfg.base_url}/mcp", file=sys.stderr, flush=True)
        await server.serve()
        if server.tunnel_error:
            raise SystemExit(f"SSH tunnel failed: {server.tunnel_error}")
        if not server.started:
            raise SystemExit(1)


def main() -> None:
    cfg = parse_args()
    logging.basicConfig(level=logging.WARNING)
    if cfg.system_prompt is not None:
        logging.getLogger("a2a_mcp.acp_backend").setLevel(logging.INFO)
    try:
        asyncio.run(run(cfg))
    except KeyboardInterrupt:
        return
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise SystemExit(f"Startup failed: {exc}") from None
