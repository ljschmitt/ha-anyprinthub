"""One short-lived anonymous local file per account, owned by a single HA connection."""

import asyncio
import secrets
import tempfile
import time

from aiohttp import web
from homeassistant.components.http import HomeAssistantView, KEY_HASS, KEY_HASS_USER

from . import DOMAIN, files, gcode, toolpath

CHUNK = 512 * 1024


class UploadView(HomeAssistantView):
    url = "/api/anyprinthub/transfer"
    name = "api:anyprinthub:transfer"
    requires_auth = True

    async def post(self, request):
        user = request[KEY_HASS_USER]
        key = request.headers.get("X-Transfer")
        upload = request.app[KEY_HASS].data[DOMAIN].get("transfers", {}).get(key)
        if not user.is_admin or not upload or upload.owner[0][0] != user.id:
            raise web.HTTPForbidden
        if not request.content_length or request.content_length > CHUNK or request.headers.get("Content-Encoding"):
            raise web.HTTPBadRequest
        try:
            offset = int(request.headers.get("X-Offset", "-1"))
            data = await request.content.readexactly(request.content_length)
            await upload.append(offset, data)
        except (OSError, ValueError, asyncio.IncompleteReadError):
            raise web.HTTPBadRequest from None
        return web.json_response({"received": upload.received})


class Transfer:
    def __init__(self, rt, owner, authorize, name, size):
        if (not files.valid_name(name) or not name.lower().endswith(gcode.SUFFIXES)
                or type(size) is not int or not 0 < size <= gcode.MAX_BYTES):
            raise ValueError
        self.rt, self.owner, self.authorize = rt, owner, authorize
        self.name, self.size = name, size
        self.key = secrets.token_urlsafe(24)
        self.received = self.sent = 0
        self.phase = "local"
        self.expires = time.monotonic() + 600
        self.lock = asyncio.Lock()
        self.fp = None
        self.cancelled = False
        self.finished = asyncio.Event()
        self.put_task = None
        self.registry = rt.hass.data[DOMAIN].setdefault("transfers", {})
        self.registry[self.key] = self

    def check(self):
        if (self.cancelled or self.rt._closed or time.monotonic() >= self.expires
                or not self.authorize() or self.registry.get(self.key) is not self):
            raise ValueError

    async def append(self, offset, data):
        async with self.lock:
            self.check()
            if (self.phase != "local" or offset != self.received or not 0 < len(data) <= CHUNK
                    or self.received + len(data) > self.size):
                raise ValueError
            if self.fp is None:
                self.fp = await self.rt.hass.async_add_executor_job(tempfile.TemporaryFile)
            if await self.rt.hass.async_add_executor_job(self.fp.write, data) != len(data):
                raise OSError
            self.received += len(data)

    async def inspect(self, model):
        async with self.lock:
            self.check()
            if self.phase != "local" or self.received != self.size:
                raise ValueError
            self.phase = "analyzing"
            result = await self.rt.hass.async_add_executor_job(gcode.analyze, self.fp, self.name, self.size, model)
            self.check()
            if not result["reason"] and model.technology == "fdm":
                animation = result["_animation"] = {}
                result["_paths"] = await self.rt.hass.async_add_executor_job(toolpath.preview, self.fp, self.name, animation)
                animation["colors"] = {str(p["index"]): p["color"] for p in result["paints"] if p.get("color")}
                self.check()
            self.phase = "ready"
            return result

    async def chunks(self):
        await self.rt.hass.async_add_executor_job(self.fp.seek, 0)
        while self.sent < self.size:
            self.check()
            block = await self.rt.hass.async_add_executor_job(self.fp.read, CHUNK)
            if not block:
                raise OSError
            self.sent += len(block)
            yield block

    async def put(self, operation):
        # Only the object transfer can be interrupted. Always finish the lock/claim cleanup.
        self.put_task = asyncio.create_task(operation)
        try:
            await self.put_task
        except asyncio.CancelledError:
            if not self.cancelled:
                raise
            raise ValueError from None
        finally:
            self.put_task = None

    async def send(self, temporary):
        self.check()
        if self.phase != "ready":
            raise ValueError
        self.phase = "reserving"
        self.expires = time.monotonic() + 660
        try:
            result = await self.rt.api.upload(self, temporary)
            self.check()
            return result
        finally:
            self.finished.set()
            await self.close()

    async def close(self):
        self.cancelled = True
        self.registry.pop(self.key, None)
        if self.put_task:
            self.put_task.cancel()
        if self.phase in ("reserving", "sending", "claiming") and not self.finished.is_set():
            return
        async with self.lock:
            if self.fp:
                fp, self.fp = self.fp, None
                await self.rt.hass.async_add_executor_job(fp.close)
            self.phase = "closed"
            self.authorize = None
