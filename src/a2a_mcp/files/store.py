"""Instance-local file capabilities. Tokens, never user paths, address stored bytes.

Only the owning event loop mutates the indexes. Byte transfers use worker threads.
Atomic manifests keep download references valid across restarts.
"""

import asyncio
import hashlib
import json
import logging
import mimetypes
import secrets
import shutil
import tempfile
import time
from collections.abc import AsyncIterable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import TypeVar

from ..config import Settings
from ..limits import BridgeError, Result

CHUNK = 256 * 1024
MAX_FILES = 10000
log = logging.getLogger(__name__)


def token() -> str:
    return secrets.token_urlsafe(32)


def validate_name(name: str) -> str:
    if (
        not name.strip()
        or name in {".", ".."}
        or len(name.encode("utf-8")) > 240
        or any(c in '/\\:<>"|?*' or ord(c) < 32 or ord(c) == 127 for c in name)
        or name.endswith((".", " "))
    ):
        raise ValueError("Use a plain filename without directories or control characters")
    return name


@dataclass
class Item:
    key: str
    name: str
    expires: float
    exchange: str | None = None
    expected: int | None = None
    size: int | None = None
    sha256: str | None = None
    upload: str | None = None
    upload_until: float = 0


@dataclass
class Exchange:
    key: str
    expires: float
    task: str | None = None
    output: bool = False
    sealed: bool = False
    input_size: int = 0
    warnings: list[str] = field(default_factory=list)


Record = TypeVar("Record", Item, Exchange)


class FileStore:
    def __init__(self, cfg: Settings) -> None:
        self.cfg = cfg
        root = (cfg.file_dir or cfg.state_dir).expanduser().resolve()
        self.root = root / f"{cfg.namespace}-{cfg.file_mode}"
        self.private = self.root / "private"
        self.shared = self.root / "shared"
        self.inbox = root.expanduser().resolve() / "inbox"
        self.private.mkdir(mode=0o700, parents=True, exist_ok=True)
        if cfg.file_mode == "shared":
            self.shared.mkdir(mode=0o700, exist_ok=True)
            self.inbox.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.items = self._load("item", Item)
        self.exchanges = self._load("exchange", Exchange)
        # No running task survives a restart. A crash may have left an output
        # URL open, even though its task can never collect another result.
        for exchange in self.exchanges.values():
            exchange.sealed = True
        self.busy: set[str] = set()
        self.staged = 0
        self.used = sum(item.size or 0 for item in self.items.values())
        self.used += sum(ex.input_size for ex in self.exchanges.values())
        self.sweep()

    def _load(self, prefix: str, cls: type[Record]) -> dict[str, Record]:
        records: dict[str, Record] = {}
        for path in self.private.glob(f"{prefix}-*.json"):
            record = cls(**json.loads(path.read_text(encoding="utf-8")))
            if record.key != path.stem.removeprefix(prefix + "-"):
                raise ValueError("File store manifest key mismatch")
            records[record.key] = record
        return records

    def _path(self, record: Item | Exchange) -> Path:
        prefix = "item" if isinstance(record, Item) else "exchange"
        return self.private / f"{prefix}-{record.key}.json"

    def save(self, record: Item | Exchange) -> None:
        path = self._path(record)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(record)), encoding="utf-8")
        tmp.replace(path)

    def blob(self, item: Item) -> Path:
        return self.private / f"{item.key}.blob"

    def link(self, item: Item, base_url: str | None = None) -> Result:
        result: Result = {
            "name": item.name,
            "ref": f"{base_url or self.cfg.base_url}/files/{item.key}",
        }
        if item.size is not None:
            result.update(
                size=item.size,
                sha256=item.sha256,
                mime_type=mimetypes.guess_type(item.name)[0] or "application/octet-stream",
            )
        return result

    def new_exchange(self, output: bool) -> Exchange:
        if len(self.exchanges) >= MAX_FILES:
            raise BridgeError("Too many active exchanges")
        entry = Exchange(token(), time.time() + self.cfg.file_ttl, output=output)
        if self.cfg.file_mode == "shared":
            folder = self.shared / entry.key
            (folder / "input").mkdir(parents=True)
            if output:
                (folder / "output").mkdir()
        self.save(entry)
        self.exchanges[entry.key] = entry
        return entry

    def prepare(self, filename: str, size: int | None, base_url: str | None = None) -> Result:
        try:
            validate_name(filename)
        except ValueError as exc:
            raise BridgeError(str(exc)) from None
        if size is not None and not 0 <= size <= self.cfg.max_file_size:
            raise BridgeError("File exceeds max-file-size")
        if len(self.items) >= MAX_FILES:
            raise BridgeError("Too many files")
        seconds = min(3600, self.cfg.file_ttl)
        now = time.time()
        item = Item(
            token(),
            filename,
            now + self.cfg.file_ttl,
            expected=size,
            upload=token(),
            upload_until=now + seconds,
        )
        self.save(item)
        self.items[item.key] = item
        return {
            "upload_url": f"{base_url or self.cfg.base_url}/files/uploads/{item.upload}",
            "file": self.link(item, base_url),
            "expires_in": seconds,
            "instructions": (
                "Use HTTP PUT to send the raw file bytes to the single-use upload_url. "
                "After HTTP 201, include this file object in send_message.files. "
                "Keep both URLs private."
            ),
        }

    def for_task(self, task_id: str | None) -> Exchange | None:
        if task_id:
            for ex in self.exchanges.values():
                if ex.task == task_id and ex.expires > time.time():
                    return ex
        return None

    def outputs(self, ex: Exchange) -> list[Item]:
        return [
            item
            for item in self.items.values()
            if item.exchange == ex.key and item.size is not None and item.expires > time.time()
        ]

    async def stage_input(
        self,
        ex: Exchange,
        name: str,
        chunks: AsyncIterable[bytes],
        *,
        expected_size: int | None = None,
        expected_hash: str | None = None,
    ) -> Path:
        """Stage shared inputs with the same per-file and aggregate limits as uploads."""
        target = self.shared / ex.key / "input" / name
        # Exclusive creation also prevents reusing a previous turn's input name.
        digest = hashlib.sha256() if expected_hash else None
        stream = await asyncio.to_thread(target.open, "xb")
        size = 0
        try:
            with stream:
                async for chunk in chunks:
                    self._reserve(size, len(chunk))
                    size += len(chunk)
                    if digest:
                        digest.update(chunk)
                    await asyncio.to_thread(stream.write, chunk)
            if expected_size is not None and size != expected_size:
                raise BridgeError("Input size mismatch")
            if expected_hash and digest and digest.hexdigest() != expected_hash.lower():
                raise BridgeError("Input hash mismatch")
            if ex.expires <= time.time():
                raise BridgeError("Exchange expired")
            ex.input_size += size
            try:
                self.save(ex)
            except OSError:
                ex.input_size -= size
                raise
            self.used += size
            return target
        except BaseException:
            await asyncio.to_thread(target.unlink, missing_ok=True)
            raise
        finally:
            self.staged -= size

    def _reserve(self, size: int, count: int) -> None:
        if size + count > self.cfg.max_file_size:
            raise BridgeError("File exceeds max-file-size")
        if self.used + self.staged + count > self.cfg.storage_limit:
            raise BridgeError("Storage limit exceeded")
        self.staged += count

    async def write(self, item: Item, chunks: AsyncIterable[bytes]) -> Item:
        """A complete, size-checked upload is published atomically. A failed PUT can retry."""
        if item.key in self.busy or item.size is not None:
            raise BridgeError("Upload already used")
        if len(self.items) >= MAX_FILES and item.key not in self.items:
            raise BridgeError("Too many files")
        self.busy.add(item.key)
        digest = hashlib.sha256()
        size = 0
        tmp: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.private, delete=False) as stream:
                tmp = Path(stream.name)
                async for chunk in chunks:
                    self._reserve(size, len(chunk))
                    size += len(chunk)
                    digest.update(chunk)
                    await asyncio.to_thread(stream.write, chunk)
            if item.expected is not None and size != item.expected:
                raise BridgeError("File size differs from declared size")
            if item.expires <= time.time() or (item.upload and item.upload_until <= time.time()):
                raise BridgeError("Upload expired")
            if item.exchange:
                ex = self.exchanges.get(item.exchange)
                if not ex or ex.sealed or ex.expires <= time.time():
                    raise BridgeError("Output exchange is closed")
            self._commit(tmp, item, size, digest.hexdigest())
            return self.items[item.key]
        finally:
            self.staged -= size
            self.busy.discard(item.key)
            if tmp is not None:
                await asyncio.to_thread(tmp.unlink, missing_ok=True)

    def _commit(self, tmp: Path, item: Item, size: int, digest: str) -> None:
        # Keep validation, atomic rename and manifest publication in one loop turn.
        completed = replace(item, size=size, sha256=digest, upload=None)
        tmp.replace(self.blob(item))
        try:
            self.save(completed)
        except OSError:
            self.blob(item).unlink(missing_ok=True)
            raise
        self.items[item.key] = completed
        self.used += size

    def discard(self, ex: Exchange) -> None:
        self._path(ex).unlink(missing_ok=True)
        if self.cfg.file_mode == "shared":
            shutil.rmtree(self.shared / ex.key, ignore_errors=True)
        if self.exchanges.pop(ex.key, None):
            self.used -= ex.input_size

    def sweep(self) -> None:
        now = time.time()
        for item in list(self.items.values()):
            if item.key in self.busy:
                continue
            if item.expires <= now or (item.upload and item.upload_until <= now):
                self.blob(item).unlink(missing_ok=True)
                self._path(item).unlink(missing_ok=True)
                self.used -= item.size or 0
                del self.items[item.key]
        for ex in list(self.exchanges.values()):
            if ex.expires <= now:
                self.discard(ex)

    async def cleanup(self) -> None:
        while True:
            await asyncio.sleep(min(self.cfg.file_ttl, 60))
            try:
                self.sweep()
            except OSError:
                log.warning("Failed to remove expired files. Retrying on the next sweep.")
