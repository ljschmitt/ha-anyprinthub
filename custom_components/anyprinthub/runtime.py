"""One account, one Cloud session, one optional MQTT worker."""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from aiohttp import DummyCookieJar
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_time_interval

from . import DOMAIN, cooldowns, storage
from .ca_store import CACHE_FILENAME, CONSENT_VERSION, valid_cache
from .cloud import Application, Cloud, CloudError
from .mqtt import MESSAGE_KINDS, Broker
from .telemetry import TERMINAL, job_readings, readings


def _utc(deadline=None):
    now = datetime.now(UTC)
    if deadline is not None:
        now += timedelta(seconds=deadline - time.monotonic())
    return now.isoformat(timespec="seconds")


@dataclass
class PrinterTraffic:
    received: Counter[str] = field(default_factory=Counter)
    processed: Counter[str] = field(default_factory=Counter)
    last_message: str | None = None
    last_type: str | None = None
    last_report: str | None = None
    report_type: str | None = None

    def record(self, kind, processed):
        kind = kind if isinstance(kind, str) and kind in MESSAGE_KINDS else "other"
        self.received[kind] += 1
        self.last_message = _utc()
        self.last_type = kind
        if processed:
            self.processed[kind] += 1
            self.last_report = self.last_message
            self.report_type = kind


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
        self.available_printers = {}
        self.models = {}
        self.values = {}
        self._updates = {}
        self._recent = {}
        self._routes = {}
        self.jobs = {}
        self._hardware = {}
        self._pending_commands = {}
        self._broker_generation = 0
        self._mqtt_ca = None
        self._busy = False
        self._idle_since = None
        self._refresh_after = 0
        self.manual_mqtt = False
        self.last_slice_report = None
        self.cloud_status = "starting"
        self.mqtt_status = "disabled"
        self.mqtt_code = None
        self.last_http_status = None
        self.last_server_code = None
        self.last_cloud_success = None
        self._traffic: dict[str, PrinterTraffic] = {}
        self.mqtt_retry_at = None
        self.last_problem = {}
        self._last_poll = None
        self._remove = []

    async def setup(self):
        if self.entry.entry_id in cooldowns(self.hass):
            raise ConfigEntryNotReady("Waiting for the cloud retry interval")
        directory = storage(self.hass)
        try:
            application = await self.hass.async_add_executor_job(Application.load, directory)
        except CloudError:
            raise ConfigEntryError("AnyPrintHub application configuration missing or invalid") from None
        self.session = async_create_clientsession(
            self.hass, verify_ssl=True, auto_cleanup=False, cookie_jar=DummyCookieJar()
        )
        self.api = Cloud(self.session, application, self.entry.data["token"],
                         profile=self.entry.data.get("profile", "slicer"), device_id=self.entry.data.get("device_id"))
        try:
            await self._sync_account(startup=True)
        except CloudError as error:
            self._cloud_error(error)
            if error.reason in {"invalid_auth", "wrong_account"}:
                raise ConfigEntryAuthFailed("Sign in to AnyPrintHub again") from None
            raise ConfigEntryNotReady("Printer cloud is unavailable") from None
        consent = self.entry.options.get("mqtt_consent")
        if self.api.profile == "web" or type(consent) is not int or consent != CONSENT_VERSION:
            return
        try:
            pem = await self.hass.async_add_executor_job(valid_cache, directory / CACHE_FILENAME)
            if not pem:
                self._mqtt_event("certificate_error")
                return
        except (OSError, ValueError):
            self._mqtt_event("certificate_error")
            return
        self._mqtt_ca = pem
        self._prepare_broker()

    def device_info(self, pid):
        return DeviceInfo(identifiers={(DOMAIN, f"{self.entry.entry_id}_{pid}")},
                          name=self.names[pid], manufacturer="Anycubic", model=self.models.get(pid) or None)

    def _mqtt_wanted(self):
        if not self.entry.options.get("print_only") or self._busy or self.manual_mqtt:
            self._idle_since = None
            return True
        if self._idle_since is None:
            self._idle_since = time.monotonic()
        return self.broker is not None and time.monotonic() - self._idle_since < 900

    def _prepare_broker(self):
        if not self._mqtt_wanted():
            self._mqtt_event("idle")
            return
        generation = self._broker_generation

        def deliver(*args):
            if generation == self._broker_generation:
                self._mqtt_event(*args)

        try:
            self.broker = Broker(
                self._routes, self.api.email, self.api.token, self._mqtt_ca,
                lambda *args: self.hass.loop.call_soon_threadsafe(deliver, *args),
                account=self.entry.data["account"],
                profile=self.api.profile,
            )
        except ValueError:
            self._mqtt_event("unavailable")
            return
        self._mqtt_event("connecting")

    async def _stop_broker(self):
        self._broker_generation += 1
        broker, self.broker = self.broker, None
        if broker:
            broker.stop()
            await self.hass.async_add_executor_job(broker.join)
            self.mqtt_status = "disconnected"
            self.mqtt_retry_at = None

    async def _sync_account(self, *, startup=False):
        """One exchange per rejected session. The polling lock serializes retries."""
        expected = self.entry.data["account"]
        previous = self._routes
        try:
            if startup:
                await self.api.identify(expected)
            await self._poll()
        except CloudError as error:
            if error.reason not in {"invalid_auth", "wrong_account"}:
                raise
            await self._stop_broker()
            access = self.entry.data.get("renewal_access")
            if error.reason != "invalid_auth" or not access or self._closed or self.api.profile != "slicer":
                raise
            candidate = Cloud(self.session, self.api.application)
            await candidate.login(access)
            await candidate.identify(expected)
            if self._closed or self.entry.data["token"] != self.api.token:
                return
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, "token": candidate.token}
            )
            self.api = candidate
            await self._poll()
        await self._reconcile_mqtt(restart=previous != self._routes)

    async def _reconcile_mqtt(self, *, restart=False):
        if not self._mqtt_ca or self._closed:
            return
        if not self._mqtt_wanted():
            if self.broker:
                await self._stop_broker()
            self._mqtt_event("idle")
        elif self.broker is None or restart:
            await self._stop_broker()
            if not self._closed:
                self._prepare_broker()
                if self.broker:
                    self.broker.start()

    @property
    def mqtt_enabled(self):
        return self._mqtt_ca is not None and not self._closed

    async def manage_mqtt(self, *, manual=None):
        """A manual request cannot grant MQTT consent, change TLS or log in to HTTP."""
        async with self._lock:
            if not self.mqtt_enabled or self.cloud_status in {"invalid_auth", "wrong_account"}:
                raise HomeAssistantError("MQTT unavailable")
            if manual is None:
                if time.monotonic() < self._refresh_after or self.broker is None:
                    raise HomeAssistantError("MQTT refresh unavailable")
                self._refresh_after = time.monotonic() + 300
            else:
                self.manual_mqtt = manual
            await self._reconcile_mqtt(restart=manual is None)
            self._notify()

    def start(self):
        self._remove.append(async_track_time_interval(self.hass, self._tick, timedelta(seconds=30)))
        # shutdown owns removal on both stop and unload. A one-shot listener
        # would already have been removed by HA before shutdown runs.
        self._remove.append(self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self.shutdown))
        if self.broker:
            self.broker.start()

    async def shutdown(self, event=None):
        if self._closed:
            return
        self._closed = True
        for unsubscribe in self._remove:
            unsubscribe()
        self._remove.clear()
        await self._stop_broker()
        if self.session:
            self.session.detach()

    async def _poll(self):
        # A concurrent MQTT event must win over the older HTTP snapshot.
        started = time.monotonic()
        rows = await self.api.printers()
        self.available_printers = {
            pid: str(row.get("name") or row.get("model") or "Printer") for pid, row in rows.items()
        }
        fresh = {}
        routes = {}
        partial = False
        busy = {pid for pid in self.entry.data["printers"] if pid in rows
                and str(rows[pid].get("device_status")) == "1"
                and str(rows[pid].get("is_printing")) == "2"}
        jobs = {}
        if busy:
            try:
                jobs = await self.api.projects(busy)
            except CloudError as error:
                if error.reason != "cannot_connect":
                    raise
                partial = True
        for pid in self.entry.data["printers"]:
            if self._closed:
                return
            row = rows.get(pid)
            self.names.setdefault(pid, str((row or {}).get("name") or "Printer"))
            if not row:
                fresh[pid] = {}
                self._traffic.pop(pid, None)
                self._hardware.pop(pid, None)
                self._updates.pop(pid, None)
                self._recent.pop(pid, None)
                continue
            self.models[pid] = model = str(row.get("machine_type", ""))
            routes[pid] = {"machine_type": model, "key": row.get("key")}
            if self._routes.get(pid) != routes[pid]:
                self._recent.pop(pid, None)
                self._hardware.pop(pid, None)
                self._updates.pop(pid, None)
                self._traffic.pop(pid, None)
            if self.jobs.get(pid, {}).get("id") != jobs.get(pid, {}).get("id"):
                recent = self._recent.get(pid, {})
                for key in list(recent):
                    if key.startswith("job_"):
                        del recent[key]
            values = readings(row, model)
            if str(row.get("device_status")) == "1":
                try:
                    detail = await self.api.info(pid)
                    values.update(readings(detail, model))
                    if model == "20030" and "build_plate_type" not in values:
                        stamp, hardware = self._hardware.get(pid, (float("-inf"), {}))
                        if started - stamp >= 300:
                            hardware = readings(await self.api.hardware(pid), model)
                            self._hardware[pid] = (started, hardware)
                        values = {**hardware, **values}
                except CloudError as error:
                    if error.reason != "cannot_connect":
                        raise
                    partial = True
                if pid in jobs:
                    values.update(job_readings(jobs[pid], model, busy=True))
            for key, (stamp, item) in self._recent.get(pid, {}).items():
                if stamp >= started or (key not in values and started - stamp <= 180):
                    values[key] = item
            if values.get("printer_online") and values["printer_online"].value == "off":
                self._recent.pop(pid, None)
                values = {"printer_online": values["printer_online"]}
            fresh[pid] = values
        self._routes = routes
        self._busy = bool(busy)
        self.jobs = jobs
        self.values = fresh
        self._last_poll = time.monotonic()
        self.last_cloud_success = _utc()
        self.cloud_status = "partial" if partial else "connected"
        if partial:
            self._problem("cloud", "partial")
        self.last_http_status = self.last_server_code = None

    def can_control(self, pid, action):
        job = self.jobs.get(pid, {})
        current = self.values.get(pid, {})
        online, state = current.get("printer_online"), current.get("job_state")
        allowed = {"pause_print": {"printing"}, "resume_print": {"paused"},
                   "cancel_print": {"printing", "paused"}}
        return bool(
            not self._closed and self.api.profile in {"slicer", "android"} and self.cloud_status == "connected"
            and self.entry.data["token"] == self.api.token
            and online and online.value == "on"
            and state and state.value in allowed.get(action, ()) and str(job.get("print_status")) == "1"
            and str(job.get("pause")) == ("1" if state.value == "paused" else "0")
            and str(job.get("id")).isascii() and str(job.get("id")).isdigit()
            and 0 < len(str(job["id"])) <= 20 and int(job["id"]) > 0
            and self._routes.get(pid, {}).get("key")
            and time.monotonic() >= self._pending_commands.get(pid, 0)
        )

    async def control(self, pid, action):
        """Check the selected device and current job again before one explicit order."""
        if self._lock.locked() or not self.can_control(pid, action):
            raise HomeAssistantError("Print control unavailable")
        project = str(self.jobs[pid]["id"])
        route = self._routes[pid]
        async with self._lock:
            try:
                await self._sync_account()
                if (not self.can_control(pid, action) or self._routes[pid] != route
                        or str(self.jobs[pid]["id"]) != project):
                    raise HomeAssistantError("Printer or job changed")
                self._pending_commands[pid] = time.monotonic() + 30
                await self.api.control(action, pid, project)
                self._last_poll = None
            except CloudError as error:
                self._cloud_error(error)
                if error.reason in {"invalid_auth", "wrong_account"} and not self._closed:
                    await self._stop_broker()
                    self.entry.async_start_reauth(self.hass)
                raise HomeAssistantError("Print command unconfirmed") from None
            finally:
                self._notify()

    def _problem(self, source, reason):
        self.last_problem = {"last_error_source": source, "last_error": reason, "last_error_at": _utc()}

    def _cloud_error(self, error):
        self._last_poll = time.monotonic()
        self.last_http_status, self.last_server_code = error.status, error.code
        self.cloud_status = error.reason
        self._problem("cloud", error.reason)
        if error.reason == "rate_limited":
            deadlines = cooldowns(self.hass)
            key = self.entry.entry_id
            deadlines[key] = max(deadlines.get(key, 0), error.retry_at or self._last_poll + 300)

    def _next_poll(self):
        if self.cloud_status in {"invalid_auth", "wrong_account"} or self._closed:
            return None
        until = cooldowns(self.hass).get(self.entry.entry_id, 0)
        if self._last_poll is None or self.cloud_status == "rate_limited":
            return until
        interval = 300 if self.mqtt_status == "ready" and self.cloud_status == "connected" else 60
        return max(until, self._last_poll + interval)

    def printer_traffic(self, pid, *, breakdown=False):
        stats = self._traffic.get(pid) or PrinterTraffic()
        details = {
            "mqtt_subscribed": bool(self.mqtt_status == "ready" and self.broker
                                    and pid in self.broker.routes.values()),
            "mqtt_received": stats.received.total(),
            "mqtt_processed": stats.processed.total(),
            "last_mqtt_message": stats.last_message,
            "last_mqtt_message_type": stats.last_type,
            "last_mqtt_report": stats.last_report,
            "last_mqtt_report_type": stats.report_type,
        }
        if breakdown:
            details["mqtt_types"] = {
                kind: {"received": count, "processed": stats.processed[kind]}
                for kind, count in sorted(stats.received.items())
            }
        return details

    def connection_details(self, pid):
        details = {
            "cloud_status": self.cloud_status,
            "mqtt_status": self.mqtt_status,
            "mqtt_ready": self.mqtt_status == "ready",
            "last_cloud_success": self.last_cloud_success,
            "mqtt_retry_at": self.mqtt_retry_at,
            **self.last_problem,
        }
        if pid is not None:
            details.update(self.printer_traffic(pid))
        due = self._next_poll()
        if due is not None:
            details["next_cloud_poll"] = _utc(max(due, time.monotonic()))
        return {key: value for key, value in details.items() if value is not None}

    async def _tick(self, now):
        if self._closed or self._lock.locked():
            return
        due = self._next_poll()
        if due is None or time.monotonic() < due:
            if self.cloud_status not in {"connected", "partial"}:
                self._notify()  # Readings can expire during a long cooldown.
            return
        async with self._lock:
            try:
                await self._sync_account()
            except CloudError as error:
                self._cloud_error(error)
                if error.reason in {"invalid_auth", "wrong_account"} and not self._closed:
                    self.entry.async_start_reauth(self.hass)
            self._notify()

    @callback
    def _mqtt_event(self, event, pid=None, update=None, kind="other"):
        if self._closed:
            return
        if event == "slice_report":
            if self.mqtt_status == "ready":
                self.last_slice_report = _utc()
            return
        if event in ("message", "report"):
            if self.mqtt_status != "ready" or pid not in self._routes:
                return
            stats = self._traffic.setdefault(pid, PrinterTraffic())
            if event == "message":
                stats.record(kind, False)
                self._notify()
                return
            state = update.get("job_state")
            previous = self.values[pid].get("job_state")
            if previous and state:
                if previous.value in TERMINAL and state.value not in TERMINAL:
                    update = {k: v for k, v in update.items() if not k.startswith("job_")}
                elif state.value == "preheating" and previous.value in {"printing", "paused"}:
                    update = {k: v for k, v in update.items() if k != "job_state"}
            stats.record(kind, bool(update))
            if not update:
                self._notify()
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
                self._last_poll = None
            retrying = event in {"disconnected", "timeout", "tls_rejected", "tls_failed"}
            if retrying or event in {"refused", "certificate_error", "credentials_error", "unavailable"}:
                self._problem("mqtt", event)
            self.mqtt_retry_at = _utc(update) if retrying and update is not None else None
            self.mqtt_code = update if event == "refused" and type(update) is int else None
            self.mqtt_status = event
        self._notify()

    def current(self, pid):
        if self.cloud_status not in {"connected", "partial"} and time.monotonic() - self._updates.get(pid, -1000) > 180:
            return {}
        return self.values.get(pid, {})

    @callback
    def _notify(self):
        if not self._closed:
            for listener in tuple(self.listeners):
                listener()
