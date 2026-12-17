"""Read one explicitly selected Worker file. Runtime defaults live in Settings."""

import os
import tomllib
from pathlib import Path
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from .config import FileMode
from .local import PRESETS, PermissionMode


def _nonempty(value: str) -> str:
    if not value.strip() or "\x00" in value:
        raise ValueError("expected non-empty text without NUL bytes")
    return value


Text = Annotated[str, AfterValidator(_nonempty)]


class _Table(BaseModel):
    # Do not coerce TOML booleans to numbers or include private input in errors.
    model_config = ConfigDict(
        extra="forbid", strict=True, hide_input_in_errors=True, allow_inf_nan=False
    )


class _Agent(_Table):
    agent: Text | None = Field(None, alias="type")
    acp: Text | None = Field(None, alias="command")
    args: list[str] | None = None
    cwd: Text | None = None
    permission_mode: PermissionMode | None = None
    acp_mode: Text | None = None
    system_prompt: Text | None = None
    system_prompt_file: Text | None = None
    system_prompt_strict: bool | None = None


class _Card(_Table):
    name: Text | None = None
    description: str | None = None
    instructions: Text | None = None
    instructions_file: Text | None = None


class _Server(_Table):
    host: Text | None = None
    port: int | None = None
    public_url: Text | None = None
    state_dir: Text | None = None


class _Task(_Table):
    task_timeout: float | None = Field(None, alias="timeout")
    max_task_timeout: float | None = Field(None, alias="max_timeout")
    max_concurrent: int | None = None
    rate_limit: int | None = None
    request_timeout: float | None = None
    request_ttl: int | None = None


class _Files(_Table):
    file_mode: FileMode | None = Field(None, alias="mode")
    file_dir: Text | None = Field(None, alias="dir")
    file_ttl: int | None = Field(None, alias="ttl")
    max_file_size: int | Text | None = None
    storage_limit: int | Text | None = None


class _SSH(_Table):
    ssh_reverse: Text | None = Field(None, alias="reverse")
    ssh_remote_port: int | None = Field(None, alias="remote_port")


class _Worker(_Table):
    agent: _Agent | None = None
    card: _Card | None = None
    server: _Server | None = None
    task: _Task | None = None
    files: _Files | None = None
    ssh: _SSH | None = None


def load_config(path: Path) -> dict[str, Any]:
    """Map explicitly set TOML keys to CLI destinations, without reading referenced files."""
    path = path.expanduser().absolute()
    if not path.is_file():
        raise ValueError(f"--config expects a regular file: {path}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        raise ValueError(f"{path}: expected UTF-8 TOML") from None
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path}: invalid TOML: {exc}") from None
    try:
        worker = _Worker.model_validate(data)
    except ValidationError as exc:
        issues = [
            f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
            for error in exc.errors(include_input=False)
        ]
        raise ValueError(f"{path}: " + "\n".join(issues)) from None
    for section, key, other in (
        ("agent", "type", "command"),
        ("agent", "system_prompt", "system_prompt_file"),
        ("card", "instructions", "instructions_file"),
    ):
        table = data.get(section, {})
        if key in table and other in table:
            raise ValueError(f"{path}: [{section}] {key} and {other} are mutually exclusive")
    tables = worker.model_dump(exclude_unset=True)
    values = {key: value for table in tables.values() for key, value in table.items()}
    if "agent" in values and values["agent"] not in PRESETS:
        raise ValueError(f"{path}: unknown agent.type, choose from {', '.join(PRESETS)}")
    if any("\x00" in arg for arg in values.get("args", [])):
        raise ValueError(f"{path}: agent.args must not contain NUL bytes")
    for key in ("cwd", "state_dir", "file_dir", "system_prompt_file", "instructions_file"):
        if key in values:
            values[key] = path.parent / Path(values[key]).expanduser()
    # A bare command still uses PATH. Keep arbitrary argv entries literal.
    if "acp" in values and os.path.dirname(values["acp"]):
        values["acp"] = str(path.parent / Path(values["acp"]).expanduser())
    return values
