"""Public delegation guidance derived from the private A2A Agent Card."""

from typing import Any

from pydantic import BaseModel

from .config import Settings


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _skill_guidance(card: dict[str, Any], description: str) -> str | None:
    # Local adapters mirror the agent name and description as their only skill.
    # Only publish additional guidance, including examples on an otherwise duplicate skill.
    name = _one_line(card["name"])
    descriptions = {_one_line(card.get("description") or ""), _one_line(description)}
    sections: list[str] = []
    for skill in card.get("skills") or []:
        title = _one_line(skill.get("name") or "")
        body = (skill.get("description") or "").strip()
        examples = [text.strip() for text in skill.get("examples") or [] if text.strip()]
        parts = []
        if title and title != name:
            parts.append(f"## {title}")
        if body and _one_line(body) not in descriptions | {title}:
            parts.append(body)
        if examples:
            parts.append("\n".join("- " + text.replace("\n", "\n  ") for text in examples))
        if parts:
            sections.append("\n\n".join(parts))
    return "\n\n".join(dict.fromkeys(sections)) or None


class AgentProfile(BaseModel):
    name: str
    description: str
    instructions: str | None = None

    @classmethod
    def from_card(cls, card: dict[str, Any], cfg: Settings) -> "AgentProfile":
        description = (cfg.description or card.get("description") or "").strip()
        return cls(
            name=_one_line(card["name"])[:128],
            description=description,
            instructions=cfg.instructions or _skill_guidance(card, description),
        )

    @property
    def summary(self) -> str:
        brief = _one_line(self.description)[:384]
        return f"{self.name} — {brief}" if brief else self.name

    def markdown(self) -> str:
        parts = [f"# {self.name}", self.description, self.instructions]
        return "\n\n".join(part for part in parts if part)
