"""Runtime configuration shared by the CLI and embedded server."""

import ipaddress
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from .local import LocalAgent


def check_url(url: str, *, query: bool = False) -> None:
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.fragment
        or parts.port == 0
        or (parts.query and not query)
        or "\\" in url
        or not url.isascii()
        or any(ord(c) < 33 or ord(c) == 127 for c in url)
    ):
        raise ValueError("Expected an absolute HTTP(S) URL without embedded credentials")


def local(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class Settings:
    url: str
    host: str = "127.0.0.1"
    port: int = 9000
    public_url: str | None = None
    rpc_url: str | None = None
    description: str | None = None
    mcp_token: str | None = field(default=None, repr=False)
    a2a_token: str | None = field(default=None, repr=False)
    max_concurrent: int = 8
    rate_limit: int = 60
    request_timeout: float = 30
    task_timeout: float = 600
    poll_interval: float = 1
    request_ttl: int = 3600
    file_mode: Literal["off", "http", "shared"] = "off"
    file_dir: Path | None = None
    file_ttl: int = 86400
    max_file_size: int = 100 * 1024**2
    storage_limit: int = 1024**3
    native_files: bool = False
    agent: LocalAgent | None = None
    instructions: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.agent and (self.url != self.agent.url or self.rpc_url or self.a2a_token):
            raise ValueError("Local agents cannot use an external A2A endpoint or credentials")
        for url in [self.url, self.public_url, self.rpc_url]:
            if url is not None:
                check_url(url)
        if not (0 < self.port <= 65535):
            raise ValueError("port must be between 1 and 65535")
        for token in (self.mcp_token, self.a2a_token):
            if token is not None and (not token or any(not 33 <= ord(c) <= 126 for c in token)):
                raise ValueError("Tokens must contain only visible ASCII characters")
        if not local(self.host) and not self.mcp_token:
            raise ValueError("Set MCP_AUTH_TOKEN before listening outside loopback")
        if (
            self.public_url
            and not local(urlsplit(self.public_url).hostname or "")
            and not self.mcp_token
        ):
            raise ValueError("Set MCP_AUTH_TOKEN when advertising an external URL")
        if self.file_mode == "off" and self.native_files:
            raise ValueError("--native-files requires file exchange to be enabled")
        if self.file_mode == "shared" and not hasattr(os, "O_NOFOLLOW"):
            raise ValueError("Shared mode needs POSIX file handles. Use --file-mode http here.")
        if self.file_mode == "shared" and self.file_dir is None:
            raise ValueError("Shared mode requires --file-dir")
        if self.file_mode != "off" and self.host in ("0.0.0.0", "::") and not self.public_url:
            raise ValueError("File sharing on a wildcard address requires --public-url")
        for value in (
            self.request_timeout,
            self.task_timeout,
            self.poll_interval,
            self.max_concurrent,
            self.rate_limit,
            self.request_ttl,
            self.file_ttl,
            self.max_file_size,
            self.storage_limit,
        ):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("Limits, timeouts and intervals must be positive")

    @property
    def base_url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return (self.public_url or f"http://{host}:{self.port}").rstrip("/")
