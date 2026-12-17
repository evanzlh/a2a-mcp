"""Separate complete public milestone lines from streamed ACP answer text."""

import re
from datetime import UTC, datetime
from io import StringIO

PROGRESS_GUIDANCE = (
    "\n\nFor long tasks, report meaningful milestones or findings as you work. "
    "Use a separate line starting with '[progress] ' followed by a short public update "
    "in the user's language. End the line with a newline. Keep the final answer separate. "
    "Exclude private reasoning, sensitive data, paths and credentials from updates and plans."
)

_MAX_REPLY = 2 * 1024 * 1024
_MAX_PROGRESS = 500
_PREFIX = "[progress] "
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_URL = re.compile(r"""https?://[^\s<>"']+""", re.IGNORECASE)


class WorkerReply:
    """One turn. Only explicit reports and active plan steps are visible while working."""

    def __init__(self) -> None:
        self.progress: dict[str, str] | None = None
        self._reported = False
        self._answer = StringIO()
        self._line = StringIO()
        self._message_id: str | None = None
        self._fence = ""
        self._size = 0

    def _publish(self, text: str) -> None:
        # File exchange URLs carry bearer credentials. Redact before truncating.
        if "/files/" in text:
            text = _URL.sub(lambda m: "[file reference]" if "/files/" in m[0] else m[0], text)
        text = text.strip()[:_MAX_PROGRESS]
        if not text:
            self.progress = None
        elif not self.progress or self.progress["text"] != text:
            self.progress = {
                "text": text,
                "updated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            }

    def plan(self, step: str) -> None:
        if not self._reported:
            self._publish(step)

    def _finish_line(self) -> None:
        line = self._line.getvalue()
        self._line.seek(0)
        self._line.truncate()
        if match := _FENCE.match(line):
            marker = match[1]
            if not self._fence:
                self._fence = marker
            elif marker.startswith(self._fence) and not line[match.end() :].strip():
                self._fence = ""
        elif not self._fence and line.startswith(_PREFIX):
            report = line[len(_PREFIX) :].strip()
            if report:
                self._reported = True
                self._publish(report)
                return
        self._answer.write(line)

    def append(self, text: str, message_id: str | None) -> None:
        # Bound all incoming text, including unterminated lines and stripped reports.
        self._size += len(text)
        if self._size > _MAX_REPLY:
            return
        if message_id != self._message_id:
            self._finish_line()
            self._message_id = message_id
            self._fence = ""
        start = 0
        while (end := text.find("\n", start)) != -1:
            self._line.write(text[start : end + 1])
            self._finish_line()
            start = end + 1
        self._line.write(text[start:])

    def answer(self) -> str | None:
        if self._size > _MAX_REPLY:
            return None
        self._finish_line()
        return self._answer.getvalue()

    def close(self) -> None:
        self._answer.close()
        self._line.close()
        self._message_id = None
        self._fence = ""
        self.progress = None
