"""Runtime configuration shared by the CLI and embedded server."""

import ipaddress
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from .local import AcpAgent, LocalAgent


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
    agent: LocalAgent | AcpAgent | None = None
    instructions: str | None = field(default=None, repr=False)
    ssh_reverse: str | None = None
    ssh_remote_port: int | None = None

    def __post_init__(self) -> None:
        if self.agent and (self.url != self.agent.url or self.rpc_url or self.a2a_token):
            raise ValueError("Local agents cannot use an external A2A endpoint or credentials")
        if self.agent and self.native_files:
            raise ValueError("--native-files requires an external A2A server")
        for url in [self.url, self.public_url, self.rpc_url]:
            if url is not None:
                check_url(url)
        if not (0 < self.port <= 65535):
            raise ValueError("port must be between 1 and 65535")
        if self.ssh_remote_port is not None:
            if self.ssh_reverse is None:
                raise ValueError("--ssh-remote-port requires --ssh-reverse")
            if not 0 < self.ssh_remote_port <= 65535:
                raise ValueError("--ssh-remote-port must be between 1 and 65535")
        if self.ssh_reverse is not None:
            self._check_ssh()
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

    def _check_ssh(self) -> None:
        # Accept SSH config aliases and IPv6 literals, never options or a command.
        assert self.ssh_reverse is not None
        user, sep, host = self.ssh_reverse.rpartition("@")
        if sep and not re.fullmatch(r"[\w.][\w.-]*", user, re.ASCII):
            raise ValueError("Invalid --ssh-reverse user. Use [user@]host or an SSH alias")
        if not re.fullmatch(r"\w[\w.-]*", host, re.ASCII):
            try:
                ipaddress.IPv6Address(host)
            except ValueError:
                raise ValueError(
                    "Invalid --ssh-reverse host. Use [user@]host or an SSH alias"
                ) from None
            if "%" in host:
                raise ValueError("Use an SSH alias for a scoped IPv6 address")
        if not self.mcp_token:
            raise ValueError("Set MCP_AUTH_TOKEN before using --ssh-reverse")

    @property
    def remote_port(self) -> int:
        return self.ssh_remote_port or self.port

    @property
    def ssh_url(self) -> str:
        return f"http://127.0.0.1:{self.remote_port}"

    @property
    def ssh_hosts(self) -> set[str]:
        if not self.ssh_reverse:
            return set()
        hosts = {f"{host}:{self.remote_port}" for host in ("127.0.0.1", "localhost")}
        if self.remote_port == 80:
            hosts.update(("127.0.0.1", "localhost"))
        return hosts

    def client_url(self, host: str) -> str:
        # Only select a configured URL. Never put arbitrary Host data into a file capability.
        return self.ssh_url if host in self.ssh_hosts else self.base_url
