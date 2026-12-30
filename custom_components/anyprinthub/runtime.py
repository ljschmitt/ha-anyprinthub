"""One account, one Cloud session, one optional MQTT worker."""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta

from aiohttp import DummyCookieJar
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.event import async_track_time_interval

from . import storage
from .ca_store import CACHE_FILENAME, CONSENT_VERSION, valid_cache
from .cloud import Application, Cloud, CloudError
from .mqtt import Broker
from .telemetry import readings


class Runtime:
    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.session = None
        self.broker = None
        self._closed = False
        self._lock = asyncio.Lock()
        self.listeners = set()
        self.names = {}
        self.models = {}
        self.values = {}
        self._updates = {}
        self._recent = {}
        self._routes = {}
        self.cloud_status = "starting"
        self.mqtt_status = "disabled"
        self.mqtt_code = None
        self.last_http_status = None
        self.last_server_code = None
        self._last_poll = 0
        self._remove = []

    async def setup(self):
        directory = storage(self.hass)
        try:
            application = await self.hass.async_add_executor_job(Application.load, directory)
        except CloudError:
            raise ConfigEntryError("AnyPrintHub application configuration missing or invalid") from None
        self.session = async_create_clientsession(
            self.hass, verify_ssl=True, auto_cleanup=False, cookie_jar=DummyCookieJar()
        )
        self.api = Cloud(self.session, application, self.entry.data["token"])
        try:
            await self.api.identify(self.entry.data["account"])
            await self._poll()
        except CloudError as error:
            if error.reason in {"invalid_auth", "wrong_account"}:
                raise ConfigEntryAuthFailed("Sign in to AnyPrintHub again") from None
            raise ConfigEntryNotReady("Printer cloud is unavailable") from None
        consent = self.entry.options.get("mqtt_consent")
        if type(consent) is not int or consent != CONSENT_VERSION:
            return
        try:
            pem = await self.hass.async_add_executor_job(valid_cache, directory / CACHE_FILENAME)
            if not pem:
                self.mqtt_status = "certificate_error"
                return
            self.broker = Broker(
                self._routes, self.api.email, self.api.token, pem,
                lambda *args: self.hass.loop.call_soon_threadsafe(self._mqtt_event, *args),
            )
        except (OSError, ValueError):
            self.mqtt_status = "certificate_error"
            return
        self.mqtt_status = "connecting"

    def start(self):
        self._remove.append(async_track_time_interval(self.hass, self._tick, timedelta(seconds=30)))
        self._remove.append(self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self.shutdown))
        if self.broker:
            self.broker.start()

    async def shutdown(self, event=None):
        if self._closed:
            return
        self._closed = True
        for unsubscribe in self._remove:
            unsubscribe()
        self._remove.clear()
        if self.broker:
            self.broker.stop()
            await self.hass.async_add_executor_job(self.broker.join)
        if self.session:
            self.session.detach()

    async def _poll(self):
        # A concurrent MQTT event must win over the older HTTP snapshot.
        started = time.monotonic()
        rows = await self.api.printers()
        fresh = {}
        routes = {}
        for pid in self.entry.data["printers"]:
            if self._closed:
                return
            row = rows.get(pid)
            self.names.setdefault(pid, str((row or {}).get("name") or "Printer"))
            if not row:
                fresh[pid] = {}
                self._updates.pop(pid, None)
                self._recent.pop(pid, None)
                continue
            self.models[pid] = model = str(row.get("machine_type", ""))
            routes[pid] = {"machine_type": model, "key": row.get("key")}
            values = readings(row, model)
            if str(row.get("device_status")) == "1":
                try:
                    detail = await self.api.info(pid)
                except CloudError as error:
                    if error.reason != "cannot_connect":
                        raise
                else:
                    values.update(readings(detail, model))
            for key, (stamp, item) in self._recent.get(pid, {}).items():
                if stamp >= started or (key not in values and started - stamp <= 180):
                    values[key] = item
            if values.get("printer_online") and values["printer_online"].value == "off":
                self._recent.pop(pid, None)
                values = {"printer_online": values["printer_online"]}
            fresh[pid] = values
        self._routes = routes
        self.values = fresh
        self._last_poll = time.monotonic()
        self.cloud_status = "connected"
        self.last_http_status = self.last_server_code = None

    async def _tick(self, now):
        if self._closed or self._lock.locked():
            return
        if self.cloud_status == "invalid_auth":
            self._notify()
            return
        interval = 300 if self.mqtt_status == "ready" else 60
        if time.monotonic() - self._last_poll < interval:
            return
        async with self._lock:
            try:
                await self._poll()
            except CloudError as error:
                self.cloud_status = error.reason
                self.last_http_status, self.last_server_code = error.status, error.code
                self._last_poll = time.monotonic()
                if error.reason == "invalid_auth" and not self._closed:
                    self.entry.async_start_reauth(self.hass)
            self._notify()

    @callback
    def _mqtt_event(self, event, pid=None, update=None):
        if self._closed:
            return
        if event == "report":
            if pid not in self._routes:
                return
            self._updates[pid] = time.monotonic()
            if "printer_online" in update and update["printer_online"].value == "off":
                self.values[pid] = {}
                self._recent.pop(pid, None)
            self._recent.setdefault(pid, {}).update({
                key: (self._updates[pid], item) for key, item in update.items()
            })
            self.values[pid].update(update)
        else:
            if self.mqtt_status == "ready" and event != "ready":
                self._last_poll = 0
            self.mqtt_code = update if event == "refused" and type(update) is int else None
            self.mqtt_status = event
        self._notify()

    def current(self, pid):
        if self.cloud_status != "connected" and time.monotonic() - self._updates.get(pid, -1000) > 180:
            return {}
        return self.values.get(pid, {})

    @callback
    def _notify(self):
        if not self._closed:
            for listener in tuple(self.listeners):
                listener()
