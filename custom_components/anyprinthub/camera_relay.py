"""Optional local Supervisor receiver. No discovery outside the Supervisor network."""

import asyncio
from ipaddress import IPv4Address, IPv4Network
import secrets
import time

import aiohttp
from aiohttp import web
from homeassistant.components.http import HomeAssistantView, KEY_HASS, KEY_HASS_USER

from . import DOMAIN
from .cloud import CloudError

SLUG = "local_anyprinthub_camera"
SOURCE = "https://github.com/ljschmitt/ha-anyprinthub#feature/anyprinthub-v2-migration"
REPOSITORY = "990d50b7"
STORE_SLUG = f"{REPOSITORY}_anyprinthub_camera"
NETWORK = IPv4Network("172.30.32.0/23")
READY = b"anyprinthub-agora-v1"


async def discover(hass):
    """Prefer a local installation. Verify the full repository source for store apps."""
    if "hassio" not in hass.config.components:
        return "unsupported", None
    try:
        from aiohasupervisor import SupervisorError, SupervisorNotFoundError
        from homeassistant.components.hassio import get_supervisor_client
    except ImportError:
        return "unsupported", None
    try:
        async with asyncio.timeout(4):
            client = get_supervisor_client(hass)
            installed = {item.slug for item in await client.addons.list()}
            if SLUG in installed:
                slug = SLUG
            elif STORE_SLUG in installed:
                if (await client.store.repository_info(REPOSITORY)).source != SOURCE:
                    return "unavailable", None
                slug = STORE_SLUG
            else:
                return "missing", None
            info = await client.addons.addon_info(slug)
            if info.slug != slug:
                return "unavailable", None
            if info.state != "started":
                return "stopped", None
            ip = IPv4Address(info.ip_address)
            if ip not in NETWORK or ip <= NETWORK[2] or ip == NETWORK.broadcast_address:
                return "unavailable", None
            url = f"http://{ip}:8100"
            async with aiohttp.ClientSession(auto_decompress=False) as client:
                async with client.get(url + "/ready", allow_redirects=False) as response:
                    if (response.status == 200 and response.content_length == len(READY)
                            and await response.read() == READY):
                        return "ready", url
    except SupervisorNotFoundError:
        return "missing", None
    except (SupervisorError, aiohttp.ClientError, OSError, ValueError, KeyError, TypeError):
        pass
    return "unavailable", None


def reserve(hass, connection, runtime, pid, revision, authorize):
    """A ticket is bound to the admin, WebSocket, current entry and printer, never a session."""
    tickets = hass.data[DOMAIN].setdefault("camera_tickets", {})
    if len(tickets) >= 16:
        raise ValueError
    key = secrets.token_urlsafe(24)
    closed = asyncio.Event()
    connection.subscriptions[key] = closed.set

    def valid():
        return (not closed.is_set() and connection.user.is_admin and authorize()
                and runtime.camera_view(pid).get("revision") == revision
                and runtime.profile(pid).model.label in ("Kobra X", "Kobra 3"))

    def expire():
        if tickets.pop(key, None):
            connection.subscriptions.pop(key, None)

    if not valid():
        connection.subscriptions.pop(key, None)
        raise ValueError
    timer = hass.loop.call_later(12, expire)
    tickets[key] = (connection, runtime, pid, revision, valid, time.monotonic() + 12, timer)
    return {"transport": "receiver", "ticket": key}


class CameraView(HomeAssistantView):
    url = "/api/anyprinthub/camera"
    name = "api:anyprinthub:camera"
    requires_auth = True

    async def get(self, request):
        if not request[KEY_HASS_USER].is_admin:
            raise web.HTTPForbidden
        state, _ = await discover(request.app[KEY_HASS])
        return web.json_response({"state": state}, headers={"Cache-Control": "no-store"})

    async def post(self, request):
        hass, user = request.app[KEY_HASS], request[KEY_HASS_USER]
        key = request.headers.get("X-Camera-Ticket")
        tickets = hass.data[DOMAIN].get("camera_tickets", {})
        ticket = tickets.get(key)
        if not user.is_admin or not ticket or ticket[0].user.id != user.id:
            raise web.HTTPForbidden
        connection, runtime, pid, revision, valid, deadline, timer = tickets.pop(key)
        timer.cancel()
        active = hass.data[DOMAIN].setdefault("camera_active", set())
        identity = (runtime.entry.entry_id, pid)

        def authorized():
            return (request.transport is not None and not request.transport.is_closing()
                    and user.is_admin and valid())

        try:
            if time.monotonic() > deadline or not authorized():
                raise web.HTTPForbidden
            if identity in active or len(active) >= 2:
                raise web.HTTPConflict
            active.add(identity)
            try:
                return await self._relay(request, runtime, pid, revision, authorized)
            finally:
                active.discard(identity)
        finally:
            connection.subscriptions.pop(key, None)

    async def _relay(self, request, runtime, pid, revision, authorized):
        _, url = await discover(request.app[KEY_HASS])
        if not url or not authorized():
            raise web.HTTPServiceUnavailable
        output = web.StreamResponse(headers={"Content-Type": "video/mp4", "Cache-Control": "no-store",
                                             "X-Accel-Buffering": "no"})
        try:
            session = await runtime.open_camera(pid, revision, False, authorized)
            if session.get("transport") != "agora" or not authorized():
                raise web.HTTPBadGateway
            # Recheck the trusted address after the potentially slow cloud request.
            if (await discover(request.app[KEY_HASS]))[1] != url or not authorized():
                raise web.HTTPServiceUnavailable
            timeout = aiohttp.ClientTimeout(total=None, connect=4, sock_read=36)
            async with aiohttp.ClientSession(timeout=timeout, auto_decompress=False) as client:
                async with client.post(url + "/stream", json=session, allow_redirects=False) as response:
                    del session
                    if response.status != 200 or response.content_type != "video/mp4" or not authorized():
                        raise web.HTTPBadGateway
                    await output.prepare(request)
                    async for chunk in response.content.iter_chunked(65536):
                        if not authorized():
                            break
                        await asyncio.wait_for(output.write(chunk), 8)
                    return output
        except (CloudError, aiohttp.ClientError, OSError, ValueError, TypeError, KeyError,
                AttributeError, RecursionError, RuntimeError):
            if output.prepared:
                return output
            raise web.HTTPBadGateway from None
