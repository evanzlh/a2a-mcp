"""Resolve presets and operator-supplied commands to the same ACP stdio launch."""

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

PermissionMode = Literal["default", "yolo"]


@dataclass(frozen=True, slots=True)
class Preset:
    name: str
    executable: str
    args: tuple[str, ...] = ()


PRESETS = {
    "codex": Preset("Codex", "codex-acp"),
    "claude": Preset("Claude Code", "claude-agent-acp"),
    "antigravity": Preset("Antigravity", "agy", ("acp",)),
    "pi": Preset("Pi", "pi-acp"),
    "omp": Preset("omp", "omp", ("acp",)),
    "codebuddy": Preset("CodeBuddy", "codebuddy", ("--acp",)),
    "dsh": Preset("DeepSeek Harness", "dsh", ("--profile", "acp")),
    "openclaw": Preset("OpenClaw", "openclaw", ("acp",)),
}


@dataclass(frozen=True, slots=True)
class AcpAgent:
    cwd: Path
    command: tuple[str, ...] = field(repr=False)
    name: str
    permission_mode: PermissionMode = "default"
    mode: str | None = None
    env: tuple[tuple[str, str], ...] = field(default=(), repr=False)

    @classmethod
    def resolve(
        cls,
        preset: str | None,
        command: str | None,
        args: list[str],
        cwd: Path | None,
        name: str | None,
        permission_mode: PermissionMode,
        mode: str | None,
        state_dir: Path,
    ) -> "AcpAgent":
        directory = (cwd or Path.cwd()).expanduser().resolve()
        if not directory.is_dir():
            raise ValueError(f"--cwd is not a directory: {directory}")
        if mode is not None and not mode.strip():
            raise ValueError("Expected a non-empty --acp-mode")
        spec = PRESETS[preset] if preset else None
        executable = command or (spec.executable if spec else "")
        path = shutil.which(os.path.expanduser(executable))
        env: tuple[tuple[str, str], ...] = ()
        if preset == "dsh":
            # Isolated tool installs may only expose a2a-mcp on PATH.
            path = path or shutil.which("dsh", path=str(Path(sys.executable).parent))
            if not os.getenv("DSH_HOME"):
                env = (("DSH_HOME", str(state_dir.expanduser().resolve() / "dsh")),)
        if not path:
            hint = "Install the ACP executable or use --acp COMMAND."
            if preset == "dsh":
                hint = "Install dsh or a2a-mcp[dsh]."
            raise ValueError(f"ACP executable not found: {executable}. {hint}")
        label = spec.name if spec else Path(path).name
        # Do not dereference symlinks. Some launchers dispatch by argv[0].
        argv = (os.path.abspath(path), *(spec.args if spec else ()), *args)
        return cls(
            directory,
            argv,
            name or f"{label} ({directory.name or directory.anchor})",
            permission_mode,
            mode,
            env,
        )
