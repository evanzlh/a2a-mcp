"""Compact MCP discovery plus optional operator-supplied Markdown."""

from pydantic import BaseModel

from .config import Settings


def _one_line(text: str) -> str:
    return " ".join(text.split())


class AgentProfile(BaseModel):
    name: str
    description: str
    instructions: str | None = None

    @classmethod
    def from_settings(cls, cfg: Settings) -> "AgentProfile":
        return cls(
            name=_one_line(cfg.agent.name)[:128],
            description=(cfg.description or "").strip(),
            instructions=cfg.instructions,
        )

    @property
    def summary(self) -> str:
        brief = _one_line(self.description)[:384]
        return f"{self.name} — {brief}" if brief else self.name

    def markdown(self) -> str:
        parts = [f"# {self.name}", self.description, self.instructions]
        return "\n\n".join(part for part in parts if part)
