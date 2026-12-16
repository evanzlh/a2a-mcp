"""Manage local A2A adapters without opening an internal network listener."""

import argparse
import hashlib
import os
import shlex
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Literal

import httpx

from . import codebuddy

PermissionMode = Literal["default", "yolo"]

# Leave native defaults (including the operator's environment) untouched unless
# explicitly requested. An absent entry means there is no supported equivalent.
_YOLO_OPTIONS: dict[str, dict[str, str | bool]] = {
    "codex": {"bypass_approvals": True},
    "claude": {"skip_permissions": True},
    "antigravity": {"skip_permissions": True},
    "codebuddy": {"skip_permissions": True},
    "omp": {"approval_mode": "yolo"},
    "dsh": {"permission_mode": "danger-full-access"},
}


def _validate_yolo(parser: argparse.ArgumentParser, kind: str, args: list[str]) -> None:
    if kind not in _YOLO_OPTIONS:
        parser.error(f"--permission-mode yolo is not supported for {kind}")
    # Avoid sending duplicate or competing mode flags to a native CLI.
    conflicts = {
        "codex": {
            "--dangerously-bypass-approvals-and-sandbox",
            "--yolo",
            "--sandbox",
            "--ask-for-approval",
            "--approve-for-me",
            "--not-so-yolo",
            "--full-auto",
        },
        "claude": {"--dangerously-skip-permissions", "--permission-mode"},
        "antigravity": {"--dangerously-skip-permissions", "--mode"},
        "codebuddy": {"--dangerously-skip-permissions", "-y", "--permission-mode"},
    }.get(kind, set())
    for arg in args:
        flag = arg.partition("=")[0]
        if flag in conflicts or (kind == "codex" and flag.startswith(("-s", "-a"))):
            parser.error(f"--permission-mode yolo conflicts with native {kind} option {flag!r}")
    if kind == "codebuddy":
        codebuddy.validate_yolo(parser)


@dataclass(frozen=True, slots=True)
class _Driver:
    label: str
    command: str
    adapter: str
    executable_param: str
    validate: Callable[[argparse.ArgumentParser, list[str]], None] | None = None
    fallback: str | None = None


DRIVERS = {
    "codex": _Driver("Codex", "codex", "codex", "codex_path"),
    "claude": _Driver("Claude Code", "claude", "claude-code", "claude_path"),
    "pi": _Driver("Pi", "pi", "pi", "pi_command"),
    "omp": _Driver("omp", "omp", "omp", "omp_command"),
    "openclaw": _Driver("OpenClaw", "openclaw", "openclaw", "openclaw_path"),
    "antigravity": _Driver("Antigravity", "agy", "antigravity", "agy_path"),
    "codebuddy": _Driver(
        "CodeBuddy",
        "codebuddy",
        "codebuddy",
        "codebuddy_path",
        validate=codebuddy.validate_args,
        fallback="cbc",
    ),
    "dsh": _Driver("DeepSeek Harness", "dsh", "deepseek-harness", "dsh_bin"),
}


@dataclass(frozen=True, slots=True)
class AcpAgent:
    """An operator-supplied ACP stdio command. Never accept argv from MCP."""

    cwd: Path
    command: tuple[str, ...] = field(repr=False)
    name: str
    permission_mode: PermissionMode = "default"
    mode: str | None = None
    kind = "acp"

    @property
    def url(self) -> str:
        # Only used to namespace local file storage, never for network access.
        identity = hashlib.sha256(os.fsencode("\0".join(self.command))).hexdigest()
        return f"http://{identity[:32]}.acp.invalid"


@dataclass(frozen=True, slots=True)
class LocalAgent:
    kind: str
    cwd: Path
    command: tuple[str, ...] = field(repr=False)
    args: tuple[str, ...] = field(repr=False)
    name: str
    sdk_options: dict[str, str | int] = field(default_factory=dict, repr=False)
    permission_mode: PermissionMode = "default"

    @property
    def url(self) -> str:
        # HTTPX routes every request in memory. This URI never goes through DNS.
        return f"http://{self.kind}.a2a.invalid"

    @classmethod
    def from_args(
        cls,
        parser: argparse.ArgumentParser,
        kind: str,
        cwd: Path | None,
        executable: str | None,
        name: str | None,
        args: list[str],
        sdk_options: dict[str, str | int],
        permission_mode: PermissionMode = "default",
    ) -> "LocalAgent":
        # Keep the pinned adapter CLI's protected protocol/session flags in sync.
        from a2a_adapter.cli import _validate_agent_args  # type: ignore[import-untyped]

        driver = DRIVERS[kind]
        if permission_mode == "yolo":
            _validate_yolo(parser, kind, args)
        if driver.validate:
            driver.validate(parser, args)
        else:
            _validate_agent_args(parser, kind, args)
        directory = (cwd or Path.cwd()).expanduser().resolve()
        if not directory.is_dir():
            parser.error(f"--cwd is not a directory: {directory}")
        label = name or (f"{driver.label} ({directory.name})" if directory.name else driver.label)
        if kind == "dsh":
            if find_spec("deepseek_harness") is None:
                parser.error(
                    "DeepSeek Harness requires the dsh extra. In the project run "
                    "'uv run --extra dsh a2a-mcp dsh' or install 'a2a-mcp[dsh]'."
                )
            # By default the SDK selects its bundled runtime, not a dsh command on PATH.
            if not executable:
                return cls(kind, directory, (), (), label, sdk_options, permission_mode)
        command = [executable or driver.command]
        if not executable and kind in {"pi", "omp"}:
            command = shlex.split(os.getenv(f"A2A_{kind.upper()}_COMMAND", driver.command))
            if not command:
                parser.error(f"A2A_{kind.upper()}_COMMAND is empty")
        path = shutil.which(os.path.expanduser(command[0]))
        if not path and not executable and driver.fallback:
            path = shutil.which(driver.fallback)
        if not path:
            parser.error(
                f"{driver.label} executable not found: {command[0]}. "
                "Install the agent CLI or pass --executable PATH."
            )
        # Preserve symlinks: some multicall launchers dispatch by argv[0].
        command[0] = os.path.abspath(path)
        return cls(
            kind, directory, tuple(command), tuple(args), label, sdk_options, permission_mode
        )

    def _adapter_options(self, driver: _Driver) -> dict[str, Any]:
        if self.kind == "dsh":
            return {
                "working_dir": str(self.cwd),
                driver.executable_param: self.command[0] if self.command else None,
                **self.sdk_options,
            }
        directory_key = "working_directory" if self.kind == "openclaw" else "working_dir"
        executable = self.command if self.kind in {"pi", "omp"} else self.command[0]
        return {
            directory_key: str(self.cwd),
            driver.executable_param: executable,
            "cli_args": list(self.args),
        }

    @asynccontextmanager
    async def transport(
        self, task_timeout: float, description: str | None
    ) -> AsyncIterator[httpx.ASGITransport]:
        from a2a_adapter import to_a2a  # type: ignore[import-untyped]

        from .adapters import local_adapter

        driver = DRIVERS[self.kind]
        text = description or f"{driver.label} agent working in {self.cwd.name or self.cwd.anchor}"
        adapter = local_adapter(
            {
                "adapter": driver.adapter,
                **self._adapter_options(driver),
                **(_YOLO_OPTIONS[self.kind] if self.permission_mode == "yolo" else {}),
                "name": self.name,
                "description": text,
                "skills": [
                    {"id": self.kind, "name": self.name, "description": text, "tags": [self.kind]}
                ],
                "timeout": task_timeout,
                # The CLI child inherits its own account and environment, not bridge credentials.
                "env_vars": {"MCP_AUTH_TOKEN": "", "A2A_AUTH_TOKEN": ""},
            }
        )
        try:
            app = to_a2a(adapter, url=self.url)
            yield httpx.ASGITransport(app=app)
        finally:
            # ASGITransport does not run lifespan shutdown. Always close the adapter,
            # including failed startup and cancellation of a running subprocess.
            await adapter.close()
