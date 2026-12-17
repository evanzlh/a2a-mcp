"""Compact MCP discovery plus optional operator-supplied Markdown."""

from pydantic import BaseModel

from .config import Settings


def _one_line(text: str) -> str:
    return " ".join(text.split())


class TaskLimits(BaseModel):
    default_task_timeout_seconds: float
    max_task_timeout_seconds: float

    @property
    def guidance(self) -> str:
        return (
            f"Tasks automatically cancel after {self.default_task_timeout_seconds:g} seconds "
            "by default. For long tasks such as log analysis, set timeout_seconds "
            f"in send_message (maximum {self.max_task_timeout_seconds:g} seconds)."
        )


class AgentProfile(BaseModel):
    name: str
    description: str
    instructions: str | None = None
    limits: TaskLimits

    @classmethod
    def from_settings(cls, cfg: Settings) -> "AgentProfile":
        return cls(
            name=_one_line(cfg.agent.name)[:128],
            description=(cfg.description or "").strip(),
            instructions=cfg.instructions,
            limits=TaskLimits(
                default_task_timeout_seconds=cfg.task_timeout,
                max_task_timeout_seconds=cfg.max_task_timeout,
            ),
        )

    @property
    def summary(self) -> str:
        brief = _one_line(self.description)[:384]
        return f"{self.name} — {brief}" if brief else self.name

    def markdown(self) -> str:
        guide = self.instructions or f"# {self.name}\n\n{self.description}".rstrip()
        return f"{guide}\n\n{self.limits.guidance}"
