"""Command line entry point. Credentials come only from the environment."""

import argparse
import asyncio
import logging
import os
import re
import sys
from pathlib import Path

import uvicorn
from a2a.utils.errors import A2AError
from httpx import HTTPError

from . import __version__
from .config import Settings
from .server import application


def byte_count(value: str) -> int:
    match = re.fullmatch(r"(\d+)([KMGT]?)I?B?", value.upper())
    if not match:
        raise argparse.ArgumentTypeError("Use bytes or a size such as 128MB")
    return int(match[1]) << (10 * " KMGT".index(match[2] or " "))


def parse_args(argv: list[str] | None = None) -> Settings:
    parser = argparse.ArgumentParser(
        prog="a2a-mcp",
        description="Expose one A2A agent at /mcp.",
        epilog="Use MCP_AUTH_TOKEN for inbound access and A2A_AUTH_TOKEN for the upstream.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--url", required=True, help="A2A base URL or full Agent Card JSON URL")
    parser.add_argument("--rpc-url", help="Override the A2A JSON-RPC endpoint")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--public-url", help="Public HTTP(S) base URL, without /mcp")
    parser.add_argument("--description", help="Override the short tool description")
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
    args = parser.parse_args(argv)
    try:
        return Settings(
            **vars(args),
            mcp_token=os.getenv("MCP_AUTH_TOKEN"),
            a2a_token=os.getenv("A2A_AUTH_TOKEN"),
        )
    except ValueError as exc:
        parser.error(str(exc))


async def run(cfg: Settings) -> None:
    async with application(cfg) as app:
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=cfg.host,
                port=cfg.port,
                access_log=False,
                ws="none",
                proxy_headers=False,
                timeout_graceful_shutdown=10,
            )
        )
        print(f"MCP endpoint: {cfg.base_url}/mcp", file=sys.stderr, flush=True)
        await server.serve()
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
        raise SystemExit(
            f"Startup failed ({type(exc).__name__}). Check the A2A URL, Agent Card, "
            "JSON-RPC support and credentials."
        ) from None
