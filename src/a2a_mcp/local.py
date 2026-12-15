"""Manage local A2A adapters without opening an internal network listener."""

import argparse
import os
import shlex
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import httpx

from . import codebuddy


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
class LocalAgent:
    kind: str
    cwd: Path
    command: tuple[str, ...] = field(repr=False)
    args: tuple[str, ...] = field(repr=False)
    name: str
    sdk_options: dict[str, str | int] = field(default_factory=dict, repr=False)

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
    ) -> "LocalAgent":
        # Keep the pinned adapter CLI's protected protocol/session flags in sync.
        from a2a_adapter.cli import _validate_agent_args  # type: ignore[import-untyped]

        driver = DRIVERS[kind]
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
                return cls(kind, directory, (), (), label, sdk_options)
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
        return cls(kind, directory, tuple(command), tuple(args), label, sdk_options)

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
