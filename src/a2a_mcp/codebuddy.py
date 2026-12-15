"""CodeBuddy Code in single-turn print mode, with one CLI session per A2A context."""

import argparse
import json
import os
import re
from contextlib import aclosing
from pathlib import Path
from typing import Any

from a2a_adapter import (  # type: ignore[import-untyped]
    AdapterMetadata,
    BaseA2AAdapter,
    UserFacingError,
    register_adapter,
)
from a2a_adapter.base_adapter import (  # type: ignore[import-untyped]
    CommandResult,
    StreamEvent,
    default_state_dir,
)

# The bridge owns the wire format, session selection and subprocess lifetime.
_MANAGED = {
    "--",
    "--print",
    "--input-format",
    "--output-format",
    "--include-partial-messages",
    "--replay-user-messages",
    "--continue",
    "--resume",
    "--session-id",
    "--fork-session",
    "--no-session-persistence",
    "--resume-session-at",
    "--rewind-files",
    "--serve",
    "--acp",
    "--bg",
    "--background",
    "--remote-control",
    "--tmux",
    "--tmux-classic",
}


def validate_args(parser: argparse.ArgumentParser, args: list[str]) -> None:
    if args and not args[0].startswith("-"):
        parser.error("CodeBuddy subcommands and prompts are managed by a2a-mcp")
    for value in args:
        option = value.partition("=")[0]
        if option in _MANAGED or re.match(r"^-y*[pcr]", option):
            parser.error(f"CodeBuddy option {option!r} is managed by a2a-mcp")


def validate_yolo(parser: argparse.ArgumentParser) -> None:
    # CodeBuddy still requests HIGH/CRITICAL approvals with -y alone. Only
    # the operator can declare that the runtime is already isolated.
    if os.getenv("CODEBUDDY_IS_SANDBOX", "").lower() not in {"1", "true", "yes", "on"}:
        parser.error(
            "CodeBuddy yolo requires CODEBUDDY_IS_SANDBOX=1 in an isolated environment "
            "to skip high-risk approvals. This variable does not create a sandbox."
        )


@register_adapter("codebuddy")
class CodeBuddyAdapter(BaseA2AAdapter):  # type: ignore[misc]
    def __init__(
        self,
        *,
        working_dir: str,
        codebuddy_path: str,
        cli_args: list[str],
        timeout: float,
        env_vars: dict[str, str],
        name: str,
        description: str,
        skills: list[dict[str, Any]],
        skip_permissions: bool = False,
    ) -> None:
        store = Path(default_state_dir("codebuddy", working_dir)) / "sessions.json"
        super().__init__(
            working_dir=working_dir,
            timeout=timeout,
            env_vars=env_vars,
            session_store_path=str(store),
        )
        self.command = [codebuddy_path, *cli_args]
        if skip_permissions:
            self.command.append("--dangerously-skip-permissions")
        self.command.extend(["-p", "--output-format", "stream-json"])
        self.metadata = AdapterMetadata(name=name, description=description, skills=skills)

    def get_metadata(self) -> AdapterMetadata:
        return self.metadata

    async def invoke(self, user_input: str, context_id: str | None = None, **kwargs: Any) -> str:
        context = kwargs.get("context")
        key = context_id or "_default"
        task_id = context.task_id if context else key
        async with self._get_context_lock(key):
            # A failed resume may have already executed tools. Never repeat the prompt.
            chunks = self._run_subprocess_streaming(
                key, task_id, user_input=user_input, allow_retry=False
            )
            async with aclosing(chunks):
                return "".join([chunk async for chunk in chunks])

    def _build_command(self, message: str, context_key: str) -> CommandResult:
        session = self._sessions.get(context_key)
        args = [*self.command, "--resume", session] if session else self.command
        return CommandResult(args=args, used_resume=bool(session), stdin=message)

    def _handle_stream_line(self, line: str) -> StreamEvent | None:
        # Only the terminal result is public. Other records can contain internal
        # context, tool arguments, intermediate answers or the original prompt.
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(event, dict) or event.get("type") not in ("result", "error"):
            return None
        text = event.get("result")
        failed = (
            event["type"] == "error"
            or event.get("is_error")
            or event.get("subtype", "success") != "success"
        )
        if failed or not isinstance(text, str) or not text.strip():
            if event.get("permission_denials"):
                raise UserFacingError(
                    "CodeBuddy could not complete the task after a permission denial."
                )
            raise UserFacingError(
                "CodeBuddy failed to return an answer. Check the CLI on the server."
            )
        session = event.get("session_id")
        if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_:-]*", session):
            raise UserFacingError("CodeBuddy returned no valid session ID.")
        return StreamEvent(text=text, session_id=session)
