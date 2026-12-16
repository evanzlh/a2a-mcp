"""Persist only the association between a bridge context and a completed ACP session."""

import sqlite3
import time
from contextlib import closing

from .config import Settings
from .limits import BridgeError


class SessionStore:
    def __init__(self, cfg: Settings):
        root = cfg.state_dir.expanduser().resolve() / cfg.namespace
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = root / "sessions.sqlite3"
        self.ttl = cfg.request_ttl
        with closing(self._open()) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS sessions ("
                "context TEXT PRIMARY KEY, native TEXT NOT NULL, expires REAL NOT NULL)"
            )
        self.prune()

    def _open(self) -> sqlite3.Connection:
        # All transactions are tiny and synchronous. Never wait on another process.
        return sqlite3.connect(self.path, timeout=0, isolation_level=None)

    def prune(self) -> None:
        with closing(self._open()) as db:
            db.execute("DELETE FROM sessions WHERE expires <= ?", (time.time(),))

    def save(self, context: str, native: str) -> None:
        with closing(self._open()) as db:
            db.execute(
                "INSERT OR REPLACE INTO sessions VALUES (?,?,?)",
                (context, native, time.time() + self.ttl),
            )

    def lookup(self, context: str) -> str:
        try:
            with closing(self._open()) as db:
                row = db.execute(
                    "SELECT native FROM sessions WHERE context = ? AND expires > ?",
                    (context, time.time()),
                ).fetchone()
                if row is None:
                    raise BridgeError("Unknown or expired ACP context. Start a new task.")
                return str(row[0])
        except sqlite3.Error:
            raise BridgeError("Cannot read ACP session state. Check the state directory.") from None

    def consume(self, context: str, native: str) -> None:
        # Only consume after a successful handshake. Once the next prompt can run,
        # a crash or cancellation must not leave a stale checkpoint behind.
        try:
            with closing(self._open()) as db:
                deleted = db.execute(
                    "DELETE FROM sessions WHERE context = ? AND native = ? AND expires > ?",
                    (context, native, time.time()),
                )
                if not deleted.rowcount:
                    raise BridgeError("ACP context expired or already in use.")
        except sqlite3.Error:
            raise BridgeError(
                "Cannot update ACP session state. Check the state directory."
            ) from None
