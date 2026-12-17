"""Binary transfer endpoints. No path lookup is made using untrusted route parameters."""

import asyncio
import time
from collections.abc import AsyncGenerator

from starlette.applications import Starlette
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route

from ..limits import BridgeError
from .store import CHUNK, FileStore, Item, token, validate_name

_UPLOAD_TIMEOUT = 600
HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


async def _read_upload(file: UploadFile) -> AsyncGenerator[bytes, None]:
    while chunk := await file.read(CHUNK):
        yield chunk


class FileRoutes:
    def __init__(self, store: FileStore) -> None:
        self.store = store
        self.slots = asyncio.Semaphore(store.cfg.max_concurrent)

    def install(self, app: Starlette) -> None:
        app.routes.extend(
            [
                Route("/files/uploads/{key}", self.upload, methods=["PUT"]),
                Route("/files/exchanges/{key}", self.upload, methods=["POST"]),
                Route("/files/{key}", self.download, methods=["GET"]),
            ]
        )

    async def download(self, request: Request) -> Response:
        item = self.store.items.get(request.path_params["key"])
        if not item or item.size is None or item.expires <= time.time():
            raise HTTPException(404)
        return FileResponse(
            self.store.blob(item),
            filename=item.name,
            media_type="application/octet-stream",
            headers=HEADERS,
        )

    async def upload(self, request: Request) -> Response:
        if self.slots.locked():
            raise HTTPException(429)
        key = request.path_params["key"]
        try:
            async with self.slots, asyncio.timeout(_UPLOAD_TIMEOUT):
                if request.method == "PUT":
                    item = next((i for i in self.store.items.values() if i.upload == key), None)
                    if not item or item.upload_until <= time.time():
                        raise HTTPException(404)
                    item = await self.store.write(item, request.stream())
                else:
                    item = await self._output(request, key)
                base = self.store.cfg.client_url(request.headers.get("host", ""))
                return JSONResponse(self.store.link(item, base), status_code=201, headers=HEADERS)
        except BridgeError as exc:
            status = 413 if "exceed" in str(exc) else 409
            raise HTTPException(status, str(exc)) from None
        except (MultiPartException, ClientDisconnect, ValueError):
            raise HTTPException(400, "Invalid upload") from None
        except TimeoutError:
            raise HTTPException(408) from None
        except OSError:
            raise HTTPException(507) from None

    async def _output(self, request: Request, key: str) -> Item:
        ex = self.store.exchanges.get(key)
        if not ex or not ex.output or ex.sealed or ex.expires <= time.time():
            raise HTTPException(404)
        if self.store.cfg.file_mode != "http":
            raise HTTPException(404)
        if (
            request.headers.get("content-type", "").partition(";")[0].lower()
            != "multipart/form-data"
        ):
            raise HTTPException(415)

        async def bounded_body() -> AsyncGenerator[bytes, None]:
            remaining = min(self.store.cfg.max_file_size, self.store.cfg.storage_limit) + 65536
            async for chunk in request.stream():
                remaining -= len(chunk)
                if remaining < 0:
                    raise HTTPException(413)
                yield chunk

        parser = MultiPartParser(request.headers, bounded_body(), max_files=1, max_fields=0)
        data = await parser.parse()
        try:
            file = data.get("file")
            if not isinstance(file, UploadFile) or not file.filename:
                raise HTTPException(400, "Send one multipart file named file")
            item = Item(token(), validate_name(file.filename), ex.expires, exchange=key)
            return await self.store.write(item, _read_upload(file))
        finally:
            await data.close()
