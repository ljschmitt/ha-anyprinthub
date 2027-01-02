"""One account, one Cloud session, one optional MQTT worker."""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import uuid4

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
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_call_later

from . import DOMAIN, ace, camera_session, controls, cooldowns, guide, hardware, parts, spools, storage
from .ca_store import CACHE_FILENAME, CONSENT_VERSION, valid_cache
from .capabilities import Profile, detect
from .models import KOBRA_X, model_number
from .history import History
from .maintenance import Firmware, Health
from .file_manager import FileManager
from .rolls import Inventory
from .cloud import Application, Cloud, CloudError
from .mqtt import MESSAGE_KINDS, Broker
from .snapshot import DRYING_KEYS, Drying, Reading, project
from .telemetry import ACTIVE, PREPARATION, TERMINAL, job_readings, mode_title, readings

ACTIVE_INTERVAL = 30
IDLE_INTERVAL = 60
CONFIRM_DELAY = 5
ACE_MQTT_TTL = 120
ACE_MEASUREMENTS = {
    "ace_current_temperature", "secondary_ace_current_temperature",
    "ace_humidity", "secondary_ace_humidity",
}


def _value(values, key):
    item = values.get(key)
    return item.value if item else None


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
        self.profiles = {}
        self.values = {}
        self._updates = {}
        self._recent = {}
        self._routes = {}
        self.jobs = {}
        self.last_renewal = None
        self._exchange_after = 0
        self.history = History(self)
        self.files = FileManager(self)
        self.rolls = Inventory(self)
        self._tracked = {}
        self._last_result = {}
        self._closing = {}
        self._snapshots = {}
        self._hardware = {}
        self._hardware_views = {}
        self._camera_views = {}
        self._opening = set()
        self._query_task = None
        self._queried = {}
        self._query_errors = set()
        self._homes = {}
        self._choices = {}
        self._choices_due = {}
        self._reasons = {}
        self._reason_due = 0
        self.parts = parts.Parts(self)
        self.preferences = controls.Preferences(self)
        self._events = {}
        self.notices = {}
        self._notice_seq = 0
        self._recordings = {}
        self.firmware = Firmware(self)
        self.health = Health(self)
        self._light_queried = set()
        self._light_retry_after = {}
        self._hardware_pending = {}
        self._hardware_readback = {}
        self._hardware_feedback = {}
        self._pending_commands = {}
        self._ace_views = {}
        self._ace_pending = {}
        self._ace_feedback = {}
        self._ace_finish = {}
        self._ace_cloud = {}
        self._ace_idle = {}
        self._cloud_idle = set()
        self._broker_generation = 0
        self._mqtt_ca = None
        self._busy = set()
        self._details = {}
        self._checks = {}
        self._cancel_poll = None
        self._cancel_drying = None
        self._drying_due = None
        self._scheduled = None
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
        self.api.observer = self._api_sample
        try:
            await self._sync_account(startup=True)
        except CloudError as error:
            self._cloud_error(error)
            if error.reason in {"invalid_auth", "wrong_account"}:
                raise ConfigEntryAuthFailed("Sign in to AnyPrintHub again") from None
            raise ConfigEntryNotReady("Printer cloud is unavailable") from None
        await self.firmware.restore()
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

    def profile(self, pid):
        return self.profiles.get(pid, Profile())

    def device_info(self, pid):
        model = self.profile(pid).model
        return DeviceInfo(identifiers={(DOMAIN, f"{self.entry.entry_id}_{pid}")},
                          name=self.names[pid], manufacturer="Anycubic",
                          model=model.label or model.number or None, model_id=model.number or None,
                          sw_version=model.firmware)

    def _set_profiles(self, profiles):
        previous, self.profiles = self.profiles, profiles
        for pid, profile in profiles.items():
            if pid not in previous or profile.model == previous[pid].model:
                continue
            registry = dr.async_get(self.hass)
            info = self.device_info(pid)
            device = registry.async_get_device_by_identifier(next(iter(info["identifiers"])), self.entry.entry_id)
            if device:
                registry.async_update_device(device.id, model=info["model"], model_id=info["model_id"],
                                             sw_version=info["sw_version"])

    @property
    def mqtt_mode(self):
        options = self.entry.options
        return options.get("mqtt_mode", "print" if options.get("print_only") else "always")

    def _mqtt_wanted(self):
        mode = self.mqtt_mode
        if mode == "never":
            return False
        if mode == "online":
            return self.manual_mqtt or any(_value(self.current(pid), "printer_online") == "on"
                                           for pid in self.values)
        drying = mode == "drying" and any(
            getattr(values.get(k), "active", False)
            for pid in self.values if _value(values := self.current(pid), "printer_online") == "on"
            for k in DRYING_KEYS
        )
        if mode == "always" or self._busy or drying or self.manual_mqtt:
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
        self.files.disconnect()
        self._broker_generation += 1
        broker, self.broker = self.broker, None
        self._reset_lights()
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
            await self._exchange(error)
            await self._poll()
        await self._reconcile_mqtt(restart=previous != self._routes)
        self._schedule_queries()

    async def _exchange(self, error):
        """One exchange under the account lock. Never replay a rejected order."""
        access = self.entry.data.get("renewal_access")
        if (error.reason != "invalid_auth" or not access or self._closed or self.api.profile != "slicer"
                or time.monotonic() < self._exchange_after):
            raise error
        previous = self.api
        expected = self.entry.data["account"]
        candidate = Cloud(self.session, previous.application)
        try:
            await candidate.login(access)
            await candidate.identify(expected)
        except CloudError as failure:
            if failure.reason in {"invalid_auth", "wrong_account"}:
                self._exchange_after = time.monotonic() + 60
            raise
        self._exchange_after = time.monotonic() + 60
        if (self._closed or self.api is not previous or self.entry.data["token"] != previous.token
                or self.entry.data.get("renewal_access") != access or self.entry.data["account"] != expected):
            raise error
        self.hass.config_entries.async_update_entry(
            self.entry, data={**self.entry.data, "token": candidate.token}
        )
        self.api = candidate
        self.api.observer = self._api_sample
        self.last_renewal = _utc()
        self.files.disconnect()

    async def _request_failure(self, error):
        self._cloud_error(error)
        if error.reason not in {"invalid_auth", "wrong_account"} or self._closed:
            return
        await self._stop_broker()
        try:
            await self._exchange(error)
            await self._poll()
            await self._reconcile_mqtt()
        except CloudError as rejected:
            self._cloud_error(rejected)
            if rejected.reason in {"invalid_auth", "wrong_account"} and not self._closed:
                self.entry.async_start_reauth(self.hass)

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
        # shutdown owns removal on both stop and unload. A one-shot listener
        # would already have been removed by HA before shutdown runs.
        self._remove.append(self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self.shutdown))
        self._schedule_poll()
        from datetime import timedelta
        from homeassistant.helpers.event import async_track_time_interval
        self.health.observe()
        self._remove.append(async_track_time_interval(self.hass, self.health.flush, timedelta(minutes=5)))
        self.history.start()
        self.rolls.schedule()
        if self.broker:
            self.broker.start()

    async def shutdown(self, event=None):
        if self._closed:
            return
        self._closed = True
        if self._query_task and not self._query_task.done():
            self._query_task.cancel()
            await asyncio.gather(self._query_task, return_exceptions=True)
        await self.health.flush()
        await self.files.close()
        await self.history.close()
        await self.rolls.close()
        if self._cancel_poll:
            self._cancel_poll()
            self._cancel_poll = None
        if self._cancel_drying:
            self._cancel_drying()
            self._cancel_drying = None
        for unsubscribe in self._remove:
            unsubscribe()
        self._remove.clear()
        await self._stop_broker()
        if self.session:
            self.session.detach()

    async def _poll(self):
        # A concurrent MQTT event must win over the older HTTP snapshot.
        started = time.monotonic()
        checking = self._checks
        self._checks = {}
        rows = await self.api.printers()
        self.available_printers = {
            pid: str(row.get("name") or row.get("model") or "Printer") for pid, row in rows.items()
        }
        fresh = {}
        profiles = self.profiles.copy()
        routes = {}
        partial = False
        busy = {pid for pid in self.entry.data["printers"] if pid in rows
                and str(rows[pid].get("device_status")) == "1"
                and str(rows[pid].get("is_printing")) == "2"}
        jobs = {}
        # On the transition to idle the final MQTT report may have been lost.
        # Only reconcile the exact project we saw running, never a historic print.
        closing = {pid for pid in self._tracked if pid not in busy and pid not in self._last_result
                   and str(rows.get(pid, {}).get("device_status")) == "1"
                   and str(rows[pid].get("is_printing")) == "1" and self._closing.get(pid, 0) < 3}
        if busy or closing:
            for pid in closing:
                self._closing[pid] = self._closing.get(pid, 0) + 1
            try:
                jobs = await self.api.projects(busy | closing, details_for=busy)
                for pid in closing:
                    candidate = jobs.get(pid, {})
                    if (str(candidate.get("id")) != self._tracked[pid]
                            or str(candidate.get("print_status")) not in ("2", "3")):
                        jobs.pop(pid, None)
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
                self._homes.pop(pid, None)
                self._choices.pop(pid, None)
                self._choices_due.pop(pid, None)
                self._forget_job(pid)
                fresh[pid] = {}
                continue
            number = model_number(row.get("machine_type"))
            route = self._routes.get(pid, {})
            changed = route.get("key") != row.get("key") or route.get("machine_type") != number
            prior = None if changed else profiles.get(pid)
            profile = detect(row, previous=prior)
            model = profile.model.codec
            if prior and prior.model != profile.model:
                self._hardware.pop(pid, None)
                self._details.pop(pid, None)
            if changed:
                self._homes.pop(pid, None)
                self._choices.pop(pid, None)
                self._choices_due.pop(pid, None)
                self._forget_job(pid)
                if pid in closing:
                    jobs.pop(pid, None)
                self._hardware.pop(pid, None)
                self._details.pop(pid, None)
            values = readings(row, model)
            if str(row.get("device_status")) == "1":
                try:
                    # The list is shared. Only fetch idle/paused details once a minute
                    # while a second printer needs the faster cadence.
                    job = jobs.get(pid, {})
                    printing = pid in busy and str(job.get("pause")) != "1"
                    stamp, detail = self._details.get(pid, (float("-inf"), {}))
                    if (printing or pid in checking or started - stamp >= IDLE_INTERVAL
                            or (pid in busy) != (pid in self._busy)
                            or job.get("id") != self.jobs.get(pid, {}).get("id")):
                        raw_detail = await self.api.info(pid)
                        profile = detect(row, raw_detail, prior)
                        if prior and profile.model != prior.model:
                            self._hardware.pop(pid, None)
                        if model != profile.model.codec:
                            model = profile.model.codec
                            values = readings(row, model)
                        detail = readings(raw_detail, model)
                        if (self.api.profile in ("slicer", "android") and profile.model.label
                                and not profile.model.conflict and not profile.model.observation_only and row.get("key")):
                            await self._workbench(pid, row, detail, started, raw_detail)
                        self._details[pid] = (started, detail)
                        spools.merge_cloud(values, detail)
                    else:
                        cached = {k: v for k, v in detail.items() if k.startswith(spools.PREFIX)}
                        spools.merge_cloud(cached, values, cached=True)
                        values = cached
                        for key, item in detail.items():
                            # ACE reports are merged below with their own expiry.
                            if key.startswith(spools.PREFIX):
                                continue
                            if key in ACE_MEASUREMENTS or key in DRYING_KEYS:
                                values.setdefault(key, item)
                            else:
                                newer = self._recent.get(pid, {}).get(key)
                                values.setdefault(key, newer[1] if newer and newer[0] >= stamp else item)
                    pending = self._hardware_pending.get(pid)
                    verify = pending and pending[0] in hardware.PROFILES
                    if number == model == KOBRA_X and (verify or not all(k in values for k in (
                            "build_plate_type", "nozzle_material", "nozzle_diameter"))):
                        stamp, settings = self._hardware.get(pid, (float("-inf"), {}))
                        if verify or started - stamp >= 300:
                            raw = await self.api.hardware(pid)
                            settings = readings(raw, model)
                            self._hardware[pid] = (started, settings)
                            self._hardware_readback[pid] = {k: hardware.profile_value(k, raw) for k in hardware.PROFILES}
                        values = {**values, **settings} if verify else {**settings, **values}
                except CloudError as error:
                    if error.reason != "cannot_connect":
                        raise
                    partial = True
                if pid in jobs:
                    controls.supplement(jobs[pid], self._homes.get(pid, {}))
                    job_values = job_readings(jobs[pid], model, busy=pid in busy)
                    # A busy printer can still have yesterday's job first in its list.
                    if (_value(job_values, "job_state") in TERMINAL
                            and str(jobs[pid].get("id")) != self._tracked.get(pid)):
                        jobs.pop(pid)
                    else:
                        values.update(job_values)
            else:
                self._details.pop(pid, None)
            if str(row.get("is_printing")) in ("1", "2"):
                values["work_state"] = Reading("busy" if pid in busy else "free")
            profiles[pid] = profile
            routes[pid] = {"machine_type": number, "key": row.get("key"), "codec": model}
            fresh[pid] = values
        if self._closed:
            return
        # Merge after the final await, including reports received for an earlier
        # printer while another printer's detail request was outstanding.
        self._cloud_idle = {pid for pid, v in fresh.items() if _value(v, "printer_online") == "on"
                           and _value(v, "work_state") == "free"}
        self._ace_cloud = {pid: spools.inventory(v) for pid, v in fresh.items()}
        self._ace_idle = {(pid, box): getattr(v.get(key), "active", None) is False
                          for pid, v in fresh.items() for box, key in enumerate(DRYING_KEYS)}
        for pid, values in fresh.items():
            if pid not in routes or self._routes.get(pid) != routes[pid]:
                self._hardware_views.pop(pid, None)
                self._hardware_feedback.pop(pid, None)
                self._hardware_pending.pop(pid, None)
                self._hardware_readback.pop(pid, None)
                self._ace_views.pop(pid, None)
                self._ace_pending.pop(pid, None)
                self._ace_feedback.pop(pid, None)
                self._ace_finish.pop(pid, None)
                self._events.pop(pid, None)
                self.notices.pop(pid, None)
                self._recordings.pop(pid, None)
                for cache in (self.files.counts, self.files.directory_state, self.files.last_refresh):
                    for key in list(cache):
                        if key[0] == pid:
                            cache.pop(key)
                self._traffic.pop(pid, None)
                self._updates.pop(pid, None)
                self._recent.pop(pid, None)
                self._checks.pop(pid, None)
                if pid not in routes:
                    self._details.pop(pid, None)
                    self._hardware.pop(pid, None)
                if _value(values, "printer_online") == "off":
                    fresh[pid] = {"printer_online": values["printer_online"]}
                continue
            profile = profiles[pid]
            previous = self.profile(pid)
            if profile.model != previous.model:
                self._recent.pop(pid, None)
                self._updates.pop(pid, None)
            if profile.complete:
                boxes = dict(profile.boxes)
                recent = self._recent.get(pid, {})
                for index, old_type in previous.boxes:
                    if index < 0 or (index in boxes and (not old_type or not boxes[index] or boxes[index] == old_type)):
                        continue
                    prefix = "secondary_" if index else ""
                    for key in list(recent):
                        if (recent[key][0] < started and key.startswith((
                            prefix + "ace_", prefix + "dry_status", f"spool:{index}:",
                        ))):
                            del recent[key]
            old_id = self._tracked.get(pid)
            new_id = str(jobs[pid]["id"]) if jobs.get(pid, {}).get("id") else None
            if self._last_poll is not None and pid not in checking and (
                (pid in busy) != (pid in self._busy) or (old_id and new_id and old_id != new_id)
            ):
                self._confirm(pid)
            self._merge_reports(pid, values, started, old_id, new_id)
        for pid, values in fresh.items():
            if _value(values, "printer_online") != "on":
                continue
            job = jobs.get(pid, {})
            if pid in busy:
                self._closing.pop(pid, None)
                if job.get("id") and str(job["id"]) != self._tracked.get(pid):
                    self._tracked[pid] = str(job["id"])
                    self._last_result.pop(pid, None)
            state = _value(values, "job_state")
            if state in TERMINAL:
                self._last_result.setdefault(pid, state)
            # Do not let an outdated cloud snapshot resurrect a finished print.
            if pid in self._last_result and state:
                final = Reading(self._last_result[pid])
                values.update(job_state=final, job_phase=final)
        self._set_profiles(profiles)
        self._snapshots.clear()
        self._routes = routes
        if self._busy - busy:
            self.history.schedule(8)
        self._busy = busy
        self.jobs = jobs
        self.values = fresh
        for pid in self.entry.data["printers"]:
            self.files.job_preview(pid)
        for pid, pending in self._hardware_pending.items():
            if pending[3] > time.monotonic():
                self._confirm(pid)
        for pid, pending in self._ace_pending.items():
            if pending[3] > time.monotonic():
                self._checks.setdefault(pid, pending[3])
        self.history.capture()
        self.rolls.schedule()
        self._last_poll = time.monotonic()
        self.last_cloud_success = _utc()
        self.cloud_status = "partial" if partial else "connected"
        if partial:
            self._problem("cloud", "partial")
        self.last_http_status = self.last_server_code = None

    def _forget_job(self, pid):
        self._tracked.pop(pid, None)
        self._closing.pop(pid, None)
        self._last_result.pop(pid, None)

    def _merge_reports(self, pid, values, started, old_id, new_id):
        recent = self._recent.get(pid, {})
        current = time.monotonic()
        cloud_state = _value(values, "job_state")
        previous = _value(self.values[pid], "job_state")
        # A completed project disappears from the active cloud list. Keep the
        # final MQTT report briefly, but never carry it to the next project.
        completed = previous in TERMINAL and "job_state" in recent
        replaced = new_id is not None and old_id != new_id and old_id is not None
        removed = (old_id is not None and new_id is None and not completed
                   and _value(values, "work_state") == "free")
        for key, (stamp, item) in list(recent.items()):
            age = current - stamp
            if key.startswith("job_") or key in (
                "wb_phase_target", "wb_unit_no", "wb_channel_no", "wb_tip",
                "print_speed_mode", "print_speed_pct", "fan_speed_pct", "aux_fan_speed_pct", "box_fan_level",
            ):
                if replaced or (removed and stamp < started):
                    del recent[key]
                    continue
                if stamp < started:
                    # A specific preparation step survives a generic cloud
                    # "preheating" response, but never a new job or terminal state.
                    detail = (key == "job_phase" and item.value in PREPARATION
                              and cloud_state == "preheating")
                    if (age > (180 if key in hardware.FANS and not new_id else IDLE_INTERVAL) or cloud_state in TERMINAL
                            or (key in values and not detail and not completed)):
                        del recent[key]
                        continue
                values[key] = item
            elif key.startswith("light_"):
                # Keep the last reading for display only while this MQTT session is alive.
                values[key] = item
            elif key.startswith(("peripheral_", "wb_")):
                if age < (360 if key.startswith("peripheral_") else 180):
                    values[key] = item
                else:
                    del recent[key]
            elif key in DRYING_KEYS:
                # An empty cloud status can persist for an entire Kobra X run.
                # Protect explicit stops from stale active snapshots as well.
                countdown = self.profile(pid).model.codec == KOBRA_X and item.active and item.remaining
                lifetime = item.remaining * 60 if countdown else ACE_MQTT_TTL
                if age >= lifetime:
                    del recent[key]
                elif countdown or not item.active or stamp >= started or key not in values:
                    values[key] = item
                else:
                    del recent[key]
            elif key.startswith(spools.PREFIX):
                if age >= ACE_MQTT_TTL or (stamp < started and spools.superseded(key, values)):
                    del recent[key]
                else:
                    values[key] = item
            elif key in ACE_MEASUREMENTS:
                # The cloud can lag behind a single-box MQTT update. A report
                # for the other box must not extend this measurement's lifetime.
                if age >= ACE_MQTT_TTL:
                    del recent[key]
                else:
                    values[key] = item
            elif stamp >= started or (key not in values and age <= 180):
                values[key] = item
        if _value(values, "printer_online") == "off":
            self._hardware_pending.pop(pid, None)
            self._hardware_feedback.pop(pid, None)
            self._hardware.pop(pid, None)
            self._recent.pop(pid, None)
            self._details.pop(pid, None)
            for key in list(values):
                if key != "printer_online":
                    del values[key]

    def _clear_lights(self, pid):
        for mapping in (self._recent.get(pid, {}), self.values.get(pid, {})):
            for key in list(mapping):
                if key.startswith("light_"):
                    del mapping[key]

    def _reset_lights(self):
        self.parts.reset()
        self.preferences.reset()
        self._light_queried.clear()
        for pid in self.values:
            for mapping in (self._recent.get(pid, {}), self.values[pid]):
                for key in list(mapping):
                    if key.startswith(("wb_", "peripheral_")):
                        del mapping[key]
            self._clear_lights(pid)
        self._snapshots.clear()

    async def _workbench(self, pid, row, detail, now, raw_detail):
        """Supplement legacy snapshots without changing routing, job identity or control rights."""
        try:
            home = await self.api.overview(pid, row)
        except CloudError as error:
            if error.reason != "cannot_connect":
                raise
            home = {}
        if not home:
            self._homes.pop(pid, None)
            if versions := guide.firmware(raw_detail):
                self._homes[pid] = {"firmware": versions, "legacy_only": True}
            return
        prior = self._homes.get(pid, {})
        home = home.copy()
        guide.enrich(home, raw_detail)
        controls.enrich(home, raw_detail, row)
        if self.api.profile == "slicer" and home.get("heads") and self.cloud_status != "invalid_auth":
            due, flags = prior.get("_assist", (0, {}))
            if now >= due:
                try:
                    flags = await self.api.assistant_flags(pid)
                except CloudError as error:
                    if error.reason != "cannot_connect":
                        raise
                    flags = {}
                due = now + 300
            home["_assist"] = due, flags
            home["assist"].update(flags)
        self._homes[pid] = home
        for key, value in readings(home, "").items():
            if key.endswith("_temp") or key == "print_count":
                detail[key] = value
        if "minutes" in home:
            detail.setdefault("total_print_time", Reading(str(home["minutes"] * 60), "s"))
        for key, field in (("has_camera", "camera"), ("has_udisk", "usb"), ("has_multi_color_box", "ace")):
            if key in home:
                detail["peripheral_" + field] = Reading("on" if home[key] else "off")
        if now >= self._choices_due.get(pid, 0):
            self._choices_due[pid] = now + 3600
            try:
                self._choices[pid] = await self.api.profile_choices(pid)
            except CloudError as error:
                if error.reason != "cannot_connect":
                    raise
                self._choices_due[pid] = now + 300
        if home.get("cleared") and self._recent.get(pid, {}).get("wb_tip", (0,))[0] <= now:
            self._recent.get(pid, {}).pop("wb_tip", None)
        if (home.get("reason") or "wb_tip" in self.values.get(pid, {})) and now >= self._reason_due:
            self._reason_due = now + 3600
            for lang in ("de", "en"):
                try:
                    self._reasons[lang] = await self.api.reasons(lang)
                except CloudError as error:
                    if error.reason != "cannot_connect":
                        raise
                    self._reason_due = now + 300

    def _issue(self, pid, current):
        tip = self._recent.get(pid, {}).get("wb_tip")
        if tip and time.monotonic() - tip[0] <= 60 and "wb_tip" in current:
            return int(tip[1].value)
        return self._homes.get(pid, {}).get("reason")

    def _workbench_view(self, pid, current):
        home = self._homes.get(pid, {})
        view = {key: home[key] for key in ("features", "size_x", "size_y", "size_z", "update", "heads",
                                          "part_skip", "curr_chamber_temp", "target_chamber_temp", "editable")
                if key in home and home[key] is not None}
        if home:
            view["v5"] = not home.get("legacy_only")
            if home.get("diameter"):
                view["diameter"] = home["diameter"]
        if pid in self.firmware.pending and self.firmware.locked(pid):
            view["firmware_pending"] = True
            if pid in self.firmware.restored:
                view["firmware_restored"] = True
        elif pid in self.firmware.outcome:
            view["firmware_result"] = self.firmware.outcome[pid]
        if reason := self._issue(pid, current):
            view["issue"] = {"code": reason, **{lang: items[reason] for lang, items in self._reasons.items()
                                                if reason in items}}
        if choices := self._choices.get(pid):
            view["profiles"] = {key: len(options) for key, options in choices.items()}
        for key, item in current.items():
            if key.startswith("wb_"):
                view[key[3:]] = item.value
        view.pop("tip", None)
        guide.view(home, current, view)
        if pid in self._busy and (flags := self.jobs.get(pid, {}).get("assist")):
            view.setdefault("assist", {}).update(flags)
        if "assist" in view:
            view["assist"].pop("refill", None)
        view.update(self.preferences.summary(pid))
        return view

    def _query_targets(self, manual=False):
        if (self._closed or self.mqtt_status != "ready" or not self.broker or not self.mqtt_enabled
                or self.api.profile not in ("android", "slicer") or self.api.token != self.entry.data.get("token")):
            return {}
        targets = {}
        for pid in self.broker.routes.values():
            profile = self.profile(pid)
            values = self.current(pid)
            if (pid not in self._routes or not profile.model.label or profile.model.conflict or profile.model.observation_only
                    or _value(values, "printer_online") != "on"):
                continue
            if hardware.lights(profile, {}):
                targets[pid, "lights"] = None
            if profile.model.technology != "fdm":
                continue
            if profile.model.number == KOBRA_X or profile.boxes or spools.inventory(values):
                targets[pid, "material"] = 180
            home = self._homes.get(pid, {})
            if 22 in (profile.functions or ()):
                targets[pid, "accessories"] = 150
            if not home or home.get("legacy_only"):
                continue
            active = pid in self._busy or _value(values, "work_state") == "busy"
            targets[pid, "temperatures"] = 25 if active else 115
            targets[pid, "fans"] = 25 if active else 115
            if "calibration_support" in home.get("features", ()):
                targets[pid, "calibration"] = 25 if _value(values, "wb_calibration") == "running" else 115
            if home.get("heads") and home.get("editable") is not False:
                targets[pid, "extruder"] = 25 if _value(values, "wb_extruder") in (
                    "heating", "switching", "extruding") else 115
        return {key: delay for key, delay in targets.items()
                if (manual and key[1] == "material") or self.entry.options.get("query_" + key[1]) is True}

    def _material_order(self, pid):
        rack = spools.inventory(self.current(pid)).get(spools.RACK, {})
        return "external" if rack.get("source") == "external" else "material"

    async def refresh_material(self, pid):
        target = pid, "material"
        async with self._lock:
            now = time.monotonic()
            if (self.cloud_status != "connected" or target not in self._query_targets(manual=True)
                    or cooldowns(self.hass).get(self.entry.entry_id, 0) > now
                    or self._queried.get(target, -1000) + 20 > now):
                raise ValueError
            self._queried[target] = now
            try:
                await self.api.query_status(pid, self._material_order(pid))
                self._query_errors.discard(target)
            except CloudError as error:
                self._query_errors.add(target)
                if error.reason == "rate_limited":
                    self._cloud_error(error)
                raise
            finally:
                self._notify()

    def _schedule_queries(self):
        """Coalesce reconnects and cloud ticks. Never send queries from a UI render."""
        targets = self._query_targets()
        self._light_queried.intersection_update(pid for pid, name in targets if name == "lights")
        if (self.cloud_status != "connected" or not targets
                or (self._query_task and not self._query_task.done())):
            return
        self._query_task = self.hass.async_create_task(self._query_status())

    def _next_query(self, now):
        for (pid, name), interval in self._query_targets().items():
            if name == "lights":
                if pid not in self._light_queried and now >= self._light_retry_after.get(pid, 0):
                    self._light_queried.add(pid)
                    self._light_retry_after[pid] = now + 60
                    return pid, name
            elif now >= self._queried.get((pid, name), -1000) + interval:
                self._queried[pid, name] = now
                return pid, name
        return None

    async def _query_status(self):
        while not self._closed:
            async with self._lock:
                now = time.monotonic()
                if self.cloud_status != "connected" or cooldowns(self.hass).get(self.entry.entry_id, 0) > now:
                    return
                target = self._next_query(now)
                if not target:
                    return
                pid, name = target
                try:
                    if name == "lights":
                        await self.api.query_lights(pid)
                    else:
                        await self.api.query_status(pid, self._material_order(pid) if name == "material" else name)
                    self._query_errors.discard(target)
                except CloudError as error:
                    self._query_errors.add(target)
                    if error.reason in {"invalid_auth", "wrong_account", "rate_limited"}:
                        await self._request_failure(error)
                        self._notify()
                        return
                    self._problem("cloud", error.reason)
                    self._notify()
            if name != "lights":
                await asyncio.sleep(0.7)

    def camera_view(self, pid):
        profile, values = self.profile(pid), self.current(pid)
        route = self._routes.get(pid)
        option = camera_session.support(profile, values)
        if (not option or self._closed or self.cloud_status != "connected"
                or self.api.profile not in ("android", "slicer") or self.api.token != self.entry.data.get("token")
                or not route or not route.get("key") or _value(values, "printer_online") != "on"):
            self._camera_views.pop(pid, None)
            return {}
        context = (route, profile.model, option.copy())
        last = self._camera_views.get(pid)
        if not last or last[0] != context:
            self._camera_views[pid] = context, uuid4().hex
        return dict(option, revision=self._camera_views[pid][1])

    def camera_busy(self, pid):
        """A simultaneous start for the same printer must fail without retrying."""
        return pid not in self._opening and self._lock.locked()

    async def open_camera(self, pid, revision, legacy, authorize):
        """One explicit start per action. Do not retain viewer credentials."""
        def check():
            view = self.camera_view(pid)
            if (not authorize() or not view or revision != view["revision"] or legacy and not view["legacy"]):
                raise ValueError
            return view

        if pid in self._opening or self._lock.locked():
            raise ValueError
        self._opening.add(pid)
        try:
            async with asyncio.timeout(35):
                async with self._lock:
                    view = check()
                    channel = self._routes[pid]["key"]
                    data = await self.api.camera_order(pid, legacy)
                check()
                result = await camera_session.prepare(self.session, data, view["legacy"], channel)
                check()
                if legacy and result["transport"] == "legacy_required":
                    raise ValueError
                return result
        finally:
            self._opening.discard(pid)

    def hardware_view(self, pid):
        """Stable confirmation tied to one printer, one job and one set of choices."""
        profile = self.profile(pid)
        values = self.current(pid)
        route = self._routes.get(pid)
        if (self._closed or not route or not route.get("key") or not profile.model.label or profile.model.observation_only
                or profile.model.conflict or _value(values, "printer_online") != "on"
                or self.api.profile not in ("android", "slicer")):
            self._hardware_views.pop(pid, None)
            return {}
        now = time.monotonic()
        job = self.jobs.get(pid, {})
        project_id = str(job.get("id", ""))
        options = {}
        lamps = hardware.lights(profile, values)
        for key, light in lamps.items():
            source = f"light_{light}"
            if len(lamps) == 1 and source not in values and "light_list" not in values:
                source = "light_auto"
            state = _value(values, source)
            item = {"current": state == "on" if state else None, "type": light}
            if state and (recent := self._recent.get(pid, {}).get(source)):
                item["reported_at"] = _utc(recent[0])
                if now - recent[0] >= 180:
                    item["last"] = item["current"]
                    item["current"] = None
            if (self._homes.get(pid, {}).get("assist", {}).get("ai") is True
                    or (pid in self._busy and job.get("assist", {}).get("ai") is True)
                    or _value(values, "wb_assist_ai") == "on"):
                item["locked"] = "ai"
            options[key] = item
        if profile.model.number == KOBRA_X:
            material = {"brass": 1, "hardened_steel": 2}.get(_value(values, "nozzle_material"))
            head = hardware.nozzle(material, _value(values, "nozzle_diameter"))
            plate = _value(values, "build_plate_type")
            idle = (pid in self._cloud_idle and pid not in self._busy
                    and _value(values, "work_state") == "free"
                    and _value(values, "job_state") not in ACTIVE | {"paused"}
                    and _value(values, "job_phase") not in PREPARATION)
            for key, value in (("nozzle_selection", head), ("build_plate_selection", plate)):
                if value not in hardware.PROFILES[key]:
                    continue
                choices = self._choices.get(pid, {}).get(key, list(hardware.PROFILES[key]))
                if value not in choices or self._homes.get(pid, {}).get("editable") is False:
                    continue
                item = {"current": value, "options": choices}
                if not idle:
                    item["locked"] = "busy"
                elif pid in self._ace_finish or (pid in self._ace_pending and self._ace_pending[pid][3] > now):
                    item["locked"] = "ace"
                options[key] = item
        resin = (profile.model.technology == "resin" and profile.model.label in
                 {"Photon Mono M5s", "Photon Mono M7 Pro"})
        printing = ((profile.model.technology == "fdm" or resin) and pid in self._busy
                    and _value(values, "work_state") == "busy"
                    and _value(values, "job_state") == _value(values, "job_phase") == "printing"
                    and str(job.get("printer_id")) == pid and hardware.identifier(project_id)
                    and str(job.get("pause")) == "0" and str(job.get("delete", 0)) == "0"
                    and _value(job_readings(job, profile.model.codec, busy=True), "job_state") == "printing")
        if printing and resin:
            reported = job_readings(job, profile.model.codec, busy=True)
            for key, (low, high) in hardware.RESIN_LIMITS.items():
                current = hardware.resin_number(key, _value(reported, "job_" + key))
                if current is not None and current == hardware.resin_number(key, _value(values, "job_" + key)):
                    options[key] = {"current": current, "min": low, "max": high}
        elif printing:
            options.update(hardware.tuning(job, values))
        result = {"items": options, "printing": printing}
        feedback = self._hardware_feedback.get(pid)
        if feedback and feedback[0] > now and feedback[1] == project_id and feedback[2]["action"] in options:
            result["feedback"] = feedback[2]
        pending = self._hardware_pending.get(pid)
        if pending:
            action, expected, target, deadline = pending
            if ((action in hardware.TUNING or action in hardware.RESIN_LIMITS) and target != project_id) or action not in options:
                self._hardware_pending.pop(pid)
            else:
                matched = options[action]["current"] == expected
                if action in hardware.PROFILES:
                    matched = matched and self._hardware_readback.get(pid, {}).get(action) == expected
                status = "confirmed" if matched else "waiting" if now < deadline else "unconfirmed"
                result["feedback"] = {"action": action, "status": status}
                if status != "waiting":
                    self._hardware_pending.pop(pid)
                    self._hardware_feedback[pid] = now + 60, project_id, result["feedback"]
                else:
                    for item in options.values():
                        item["locked"] = "waiting"
        if not options:
            self._hardware_views.pop(pid, None)
            return {}
        if self.cloud_status != "connected" or self.api.token != self.entry.data.get("token"):
            for item in options.values():
                item["locked"] = "cloud"
        elif self._pending_commands.get(pid, 0) > now:
            for item in options.values():
                item["locked"] = "waiting"
        if self.firmware.locked(pid):
            for item in options.values():
                item.setdefault("locked", "waiting")
        context = (route, profile.model, project_id, options, printing)
        last = self._hardware_views.get(pid)
        if not last or last[0] != context:
            self._hardware_views[pid] = context, uuid4().hex
        result["revision"] = self._hardware_views[pid][1]
        return result

    async def adjust(self, pid, action, value, revision, authorize=lambda: True):
        """One confirmed write at most, with fresh account and device checks."""
        def check():
            view = self.hardware_view(pid)
            item = view.get("items", {}).get(action)
            if (view.get("revision") != revision or not hardware.accepts(action, value, item)
                    or not authorize()):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="setting_changed")
            return item

        if self._lock.locked():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="setting_busy")
        check()
        async with self._lock:
            try:
                self._confirm(pid)
                await self._sync_account()
                item = check()
                project_id = str(self.jobs.get(pid, {}).get("id", ""))
                context = {}
                if action in hardware.PROFILES:
                    raw = await self.api.hardware(pid)
                    count = hardware.channels(raw)
                    if count is None or hardware.profile_value(action, raw) != item["current"]:
                        self._hardware.pop(pid, None)
                        self._confirm(pid)
                        raise HomeAssistantError("Hardware changed or printer busy")
                    context["count"] = count
                    check()
                    self._hardware.pop(pid, None)
                    self._hardware_readback.pop(pid, None)
                elif action in hardware.LIGHTS:
                    context["light"] = item["type"]
                else:
                    context["project"] = project_id
                self._hardware_feedback.pop(pid, None)
                self._hardware_pending[pid] = (action, value, project_id, time.monotonic() + 30)
                self._confirm(pid)
                await self.api.adjust(pid, action, value, **context)
            except CloudError as error:
                await self._request_failure(error)
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="setting_unconfirmed") from None
            finally:
                self._notify()

    def ace_view(self, pid):
        """Bind confirmations to a printer, its current inventory and observed state."""
        profile = self.profile(pid)
        values = self.current(pid)
        route = self._routes.get(pid)
        if (self._closed or self.firmware.locked(pid) or self.api.profile not in ("android", "slicer")
                or self.cloud_status != "connected" or self.api.token != self.entry.data.get("token")
                or not route or not route.get("key") or profile.model.conflict
                or profile.model.technology != "fdm" or not profile.model.label or profile.model.observation_only
                or _value(values, "printer_online") != "on"):
            self._ace_views.pop(pid, None)
            return {}
        groups = spools.inventory(values)
        idle = (pid in self._cloud_idle and pid not in self._busy and _value(values, "work_state") == "free"
                and _value(values, "job_state") not in ACTIVE | {"paused"}
                and _value(values, "job_phase") not in PREPARATION)
        units = dict(profile.boxes)
        now = time.monotonic()
        result = {}
        pending = self._ace_pending.get(pid)
        if pending:
            box, action, args, deadline = pending
            dry = values.get(DRYING_KEYS[box])
            if ace.matches(groups.get(ace.GROUPS[box]), dry, action, args):
                self._ace_pending.pop(pid)
                self._ace_feedback[pid] = now + 60, box, action, args.get("slot"), "confirmed"
            elif now >= deadline:
                result["unconfirmed"] = box
            else:
                result["waiting"] = box
            if pid in self._ace_pending:
                result["feedback"] = {"box": box, "action": action, "slot": args.get("slot"),
                                      "status": "waiting" if now < deadline else "unconfirmed"}
        if pid not in self._ace_pending and pid in self._ace_feedback:
            until, box, action, slot, status = self._ace_feedback[pid]
            if now < until:
                result["feedback"] = {"box": box, "action": action, "slot": slot, "status": status}
        finish = self._ace_finish.get(pid)
        if finish and (finish[0] not in units or pid in self._busy
                       or not groups.get(ace.GROUPS[finish[0]], {}).get("connected")):
            self._ace_finish.pop(pid)
            finish = None
        boxes = {}
        for box, key in enumerate(ace.GROUPS):
            if box not in units or key not in groups or not groups[key]["connected"]:
                continue
            active = getattr(values.get(DRYING_KEYS[box]), "active", None)
            actions = ace.available(groups, box, active, idle, finish)
            if (finish and finish[0] == box and pid in self._cloud_idle and pid not in self._busy
                    and _value(values, "job_state") not in ACTIVE | {"paused"}):
                # The motor itself can make workReport busy while the printer is idle.
                actions["finish"] = [finish[1]]
            if ("waiting" in result or (pid in self._hardware_pending
                                       and self._hardware_pending[pid][0] in hardware.PROFILES
                                       and self._hardware_pending[pid][3] > now)):
                actions = {k: v for k, v in actions.items() if k in ("finish", "stop")}
            boxes[str(box)] = actions
        if not boxes:
            self._ace_views.pop(pid, None)
            return {}
        result.update(boxes=boxes, presets=ace.presets(self.entry.options), materials=list(ace.MATERIALS), idle=idle)
        context = (route, profile.model, units, groups, {k: v for k, v in result.items() if k != "feedback"})
        previous = self._ace_views.get(pid)
        if not previous or context != previous[0]:
            self._ace_views[pid] = context, uuid4().hex
        result["revision"] = self._ace_views[pid][1]
        return result

    async def control_ace(self, pid, box, action, args, revision, authorize=lambda: True):
        """Refresh passively under the account lock. Never retry a physical action."""
        def permitted():
            view = self.ace_view(pid)
            return (view.get("revision") == revision and ace.allowed(view, box, action, args)
                    and authorize())

        if self._lock.locked() or not permitted():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="ace_locked")
        async with self._lock:
            try:
                self._confirm(pid)
                await self._sync_account()
                if not permitted():
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="setting_changed")
                # Recent MQTT can mask a changed slot in a cloud response.
                group = self._ace_cloud.get(pid, {}).get(ace.GROUPS[box])
                live = spools.inventory(self.current(pid))
                if (not group or not group["connected"]
                        or (action == "edit" and ace.matches(group, None, action, args))
                        or (action in ("edit", "feed", "retract") and self._ace_cloud[pid] != live)
                        or (action == "refill" and (group["auto_feed"] is None or group["auto_feed"] == args["enabled"]
                                                    or live[ace.GROUPS[box]]["auto_feed"] == args["enabled"]))
                        or (action == "dry" and not self._ace_idle.get((pid, box)))):
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="ace_changed")
                if action == "feed":
                    self._ace_finish[pid] = (box, args["slot"])
                self._ace_feedback.pop(pid, None)
                self._ace_pending[pid] = (box, action, args, time.monotonic() + 30)
                self._confirm(pid)
                await self.api.ace_control(pid, action, box, args)
                if action == "finish":
                    self._ace_feedback[pid] = time.monotonic() + 60, box, action, args["slot"], "accepted"
                    self._ace_finish.pop(pid, None)
                    self._ace_pending.pop(pid, None)
            except CloudError as error:
                await self._request_failure(error)
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="setting_unconfirmed") from None
            finally:
                self._notify()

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
            and not self.profile(pid).model.conflict and not self.profile(pid).model.observation_only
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
                await self._request_failure(error)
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

    def _confirm(self, pid):
        # Coalesce a burst of preparation messages without postponing the check.
        self._checks.setdefault(pid, time.monotonic() + CONFIRM_DELAY)

    def _poll_interval(self):
        if self.cloud_status not in ("connected", "partial"):
            return IDLE_INTERVAL
        for pid, values in self.values.items():
            state = _value(values, "job_state")
            if _value(values, "printer_online") != "on" or state == "paused" or state in TERMINAL:
                continue
            if (pid in self._busy or state in ACTIVE or _value(values, "wb_calibration") == "running"
                    or _value(values, "wb_extruder") in ("heating", "switching", "extruding")):
                return ACTIVE_INTERVAL
        return IDLE_INTERVAL

    def _next_poll(self):
        if self.cloud_status in {"invalid_auth", "wrong_account"} or self._closed:
            return None
        until = cooldowns(self.hass).get(self.entry.entry_id, 0)
        if self._last_poll is None or self.cloud_status == "rate_limited":
            return until
        if self._checks:
            return max(until, min(self._checks.values()))
        return max(until, self._last_poll + self._poll_interval())

    @callback
    def _schedule_poll(self):
        if not self._remove or self._closed:
            return
        due = self._next_poll()
        if due == self._scheduled and self._cancel_poll is not None:
            return
        if self._cancel_poll:
            self._cancel_poll()
            self._cancel_poll = None
        self._scheduled = due
        if due is not None:
            delay = max(0.1, due - time.monotonic())
            if self.cloud_status == "rate_limited":
                delay = min(delay, 30)  # Expire stale readings without contacting the server.
            self._cancel_poll = async_call_later(self.hass, delay, self._timer_fired)

    async def _timer_fired(self, now):
        self._scheduled = self._cancel_poll = None
        try:
            await self._tick(now)
        except Exception:
            # Never retry an unexpected failure in a tight loop.
            self._checks.clear()
            self._cloud_error(CloudError("cannot_connect"))
            raise
        finally:
            self._schedule_poll()

    def notice(self, pid, kind, **details):
        """One short, structured feed per device. No account data, paths or printer payloads."""
        if self._closed:
            return
        self._notice_seq += 1
        data = {"type": kind, **details}
        feed = self.notices.setdefault(pid, [])
        feed.insert(0, dict(data, at=_utc(), sequence=self._notice_seq))
        del feed[20:]
        entity = er.async_get(self.hass).async_get_entity_id(
            "sensor", DOMAIN, f"{self.entry.entry_id}_{pid}_printer_status"
        )
        if entity:
            self.hass.bus.async_fire("anyprinthub_event", dict(data, entity_id=entity))

    def _record_status(self):
        """Keep only transitions and bounded codes, never printer IDs or payloads in the export."""
        now = time.monotonic()
        for pid in self.values:
            events = self._events.setdefault(pid, [])
            values = self.current(pid)
            code = self._issue(pid, values) if _value(values, "printer_online") == "on" else None
            event = (self.cloud_status, self.mqtt_status, _value(values, "work_state"), code)
            if not events or events[-1][1] != event:
                events.append((now, event))
            events[:] = [row for row in events[-30:] if now - row[0] <= 900]

            recording = self._recordings.get(pid)
            if recording and "stop" not in recording and now < recording["start"] + 900:
                rows = recording["changes"]
                state = (*event, _value(values, "job_state"))
                if not rows or rows[-1][1] != state:
                    rows.append((now, state))
                    del rows[:-180]
                recording["reports"] = self.printer_traffic(pid, breakdown=True)["mqtt_types"]

    def _sample(self, pid, source, kind, outcome, duration=None):
        data = self._recordings.get(pid)
        if not data:
            return
        elapsed = time.monotonic() - data["start"]
        if elapsed < 900 and "stop" not in data:
            samples = data.setdefault("samples", [])
            samples.append(dict(second=int(elapsed), source=source, kind=kind, result=outcome, ms=duration))
            del samples[:-120]

    def _api_sample(self, pid, kind, outcome, duration):
        for selected in tuple(self._recordings):
            if pid is None or pid == selected:
                self._sample(selected, "cloud", kind, outcome, duration)

    def stop_recording(self, pid):
        self._record_status()
        if data := self._recordings.get(pid):
            data.setdefault("stop", time.monotonic())
        return self.export_status(pid)

    def start_recording(self, pid):
        baseline = self.printer_traffic(pid, breakdown=True)["mqtt_types"]
        self._recordings[pid] = {"start": time.monotonic(), "baseline": baseline, "changes": [], "reports": {}}
        self._record_status()
        return {"duration_s": 900}

    def _recording(self, pid, now):
        data = self._recordings.get(pid)
        if not data:
            return None
        elapsed = data.get("stop", now) - data["start"]
        return {"active": "stop" not in data and elapsed < 900, "samples": data.get("samples", []), "seconds": min(900, int(elapsed)),
                "reports": {kind: {k: max(0, v - data["baseline"].get(kind, {}).get(k, 0))
                                   for k, v in counts.items()} for kind, counts in data["reports"].items()},
                "changes": [{"second": int(stamp - data["start"]), "cloud": cloud, "mqtt": mqtt,
                             "work": work, "error_code": code, "job": job}
                            for stamp, (cloud, mqtt, work, code, job) in data["changes"]]}

    def export_status(self, pid):
        self._record_status()
        now = time.monotonic()
        info = self.printer_traffic(pid, breakdown=True)
        return {"schema": 1, "mode": self.mqtt_mode if self.mqtt_enabled else "never",
                "subscribed": info["mqtt_subscribed"], "reports": info["mqtt_types"],
                "recording": self._recording(pid, now),
                "directories": {key: state for (target, key), state in self.files.directory_state.items()
                                if target == pid},
                "queries_failed": [k for k, item in info["status_queries"].items() if item["error"]],
                "events": [{"age_s": int(now - stamp), "cloud": cloud, "mqtt": mqtt,
                            "work": work, "error_code": code}
                           for stamp, (cloud, mqtt, work, code) in self._events.get(pid, ())]}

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
            details["status_queries"] = {
                name: {"sent_at": _utc(stamp), "error": (target, name) in self._query_errors}
                for (target, name), stamp in self._queried.items() if target == pid
            }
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
            "session_renewable": bool(self.api.profile == "slicer" and self.entry.data.get("renewal_access")),
            "last_session_renewal": self.last_renewal,
            "cloud_poll_interval": self._poll_interval(),
            "mqtt_retry_at": self.mqtt_retry_at,
            **self.last_problem,
        }
        if pid is not None:
            details.update(self.printer_traffic(pid))
            details["light_query"] = ("error" if (pid, "lights") in self._query_errors else
                                      "sent" if pid in self._light_queried else
                                      "pending" if self.entry.options.get("query_lights") else "disabled")
            details["directory_checks"] = {drive: state for (printer, drive), state in
                                           self.files.directory_state.items() if printer == pid}
        due = self._next_poll()
        if due is not None:
            details["next_cloud_poll"] = _utc(max(due, time.monotonic()))
        return {key: value for key, value in details.items() if value is not None}

    async def _tick(self, now):
        if self._closed:
            return
        async with self._lock:
            due = self._next_poll()
            if due is None or time.monotonic() < due:
                if self.cloud_status not in {"connected", "partial"}:
                    self._notify()  # Readings can expire during a long cooldown.
                return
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
        if event == "ai":
            if self.mqtt_status == "ready" and pid in self._routes:
                self.preferences.receive(pid, update)
            return
        if event == "skip":
            if self.mqtt_status == "ready" and pid in self._routes:
                self.parts.receive(pid, update)
            return
        if event == "deleted":
            if self.mqtt_status == "ready" and pid in self._routes:
                self.files.deleted(pid, update)
            return
        if event == "files":
            if self.mqtt_status == "ready" and pid in self._routes:
                self.files.receive(pid, update)
                self._traffic.setdefault(pid, PrinterTraffic()).record("file", True)
            return
        if event == "slice_report":
            if self.mqtt_status == "ready":
                self.last_slice_report = _utc()
            return
        if event in ("message", "report"):
            if self.mqtt_status != "ready" or pid not in self._routes:
                return
            self._sample(pid, "mqtt", kind if kind in MESSAGE_KINDS else "other", event)
            stats = self._traffic.setdefault(pid, PrinterTraffic())
            live = kind in ("light", "peripherie", "video", "extrudeControl", "calibration", "fan", "tempature")
            if event == "message" or (live and _value(self.values.get(pid, {}), "printer_online") != "on"):
                stats.record(kind, False)
                self._notify()
                return
            task = None
            if "_task" in update:
                update = dict(update)
                task = update.pop("_task").value
                job = self.jobs.get(pid, {})
                known = {str(job.get("taskid")), str(job.get("id")), self._tracked.get(pid)}
                if self._tracked.get(pid) and task not in known:
                    self._confirm(pid)
                    stats.record(kind, False)
                    self._notify()
                    return
            state = update.get("job_state")
            previous = self.values[pid].get("job_state")
            work = _value(update, "work_state")
            prior_work = _value(self.values[pid], "work_state")
            if work and work != prior_work and (work == "busy" or prior_work == "busy"):
                self._confirm(pid)
            if state and ((state.value in ACTIVE and (not previous or previous.value in TERMINAL)
                           and pid not in self._busy)
                          or (state.value in TERMINAL and (not previous or previous.value not in TERMINAL))):
                self._confirm(pid)
            if pid in self._last_result or (previous and previous.value in TERMINAL):
                # Wait for a new cloud project before accepting late print data.
                if state and state.value in ACTIVE:
                    self._confirm(pid)
                update = {k: v for k, v in update.items() if not k.startswith("job_")}
            elif state and state.value in TERMINAL:
                self._last_result[pid] = state.value
            elif previous and state and state.value == "preheating" and previous.value in {"printing", "paused"}:
                update = {k: v for k, v in update.items() if k != "job_state"}
                if previous.value == "paused" or _value(update, "job_phase") not in PREPARATION:
                    update.pop("job_phase", None)
            if ("job_time_remaining" in update or _value(update, "job_state") in TERMINAL | {"paused"}):
                for key in ("job_eta", "job_eta_source"):
                    self.values[pid].pop(key, None)
                    self._recent.get(pid, {}).pop(key, None)
            if "job_state" in update and "job_phase" not in update:
                self.values[pid].pop("job_phase", None)
                self._recent.get(pid, {}).pop("job_phase", None)
            stats.record(kind, bool(update))
            if not update:
                self._notify()
                return
            self._updates[pid] = time.monotonic()
            if "printer_online" in update and update["printer_online"].value == "off":
                self.values[pid] = {}
                self._hardware_pending.pop(pid, None)
                self._hardware_feedback.pop(pid, None)
                self._hardware_views.pop(pid, None)
                self._hardware.pop(pid, None)
                self._ace_finish.pop(pid, None)
                self._recent.pop(pid, None)
                self._details.pop(pid, None)
            if "wb_tip" in update:
                self._confirm(pid)
            if "job_phase" in update:
                for key in ("wb_unit_no", "wb_channel_no", "wb_phase_target"):
                    self._recent.get(pid, {}).pop(key, None)
                    self.values[pid].pop(key, None)
            if "wb_calibration" in update:
                for key in ("wb_step", "wb_remaining"):
                    self._recent.get(pid, {}).pop(key, None)
                    self.values[pid].pop(key, None)
            for key in DRYING_KEYS:
                dry = update.get(key)
                if not dry or not dry.raw_duration or dry.raw_duration % 60:
                    continue
                total = dry.raw_duration // 60
                previous = self.current(pid).get(key)
                same = previous and previous.active and previous.total == total and previous.target == dry.target
                periodic = dry.periodic and self.profile(pid).model.firmware == "2.0.2.2"
                if (same or periodic) and dry.remaining and dry.remaining <= total:
                    update[key] = Drying(True, dry.target, dry.remaining, total)
            if "light_list" in update:
                self._clear_lights(pid)
            self._recent.setdefault(pid, {}).update({
                key: (self._updates[pid], item) for key, item in update.items()
            })
            self.values[pid].update(update)
            if "printer_online" in update:
                self._schedule_queries()
            if any(k.startswith(spools.PREFIX) for k in update):
                self.rolls.schedule()
            if "job_state" in update and state and state.value in TERMINAL:
                self.history.finish(pid, task, state.value)
        else:
            if self.mqtt_status == "ready" and event != "ready":
                self._reset_lights()
                self.files.disconnect()
                self._last_poll = None
            retrying = event in {"disconnected", "timeout", "tls_rejected", "tls_failed"}
            if retrying or event in {"refused", "certificate_error", "credentials_error", "unavailable"}:
                self._problem("mqtt", event)
            self.mqtt_retry_at = _utc(update) if retrying and update is not None else None
            self.mqtt_code = update if event == "refused" and type(update) is int else None
            self.mqtt_status = event
            if event == "ready":
                self._schedule_queries()
        self._notify()

    @staticmethod
    def _resin_volume(job):
        from .history import _material
        amount = _material(job)
        if amount.get("unit") in ("mL", "ml", "L"):
            return round(amount["amount"] * (1000 if amount["unit"] == "L" else 1), 3)
        return None

    def snapshot(self, pid):
        """One filtered data set per device and notification for all HA entities."""
        if pid not in self._snapshots:
            profile = self.profile(pid)
            current = profile.filter_values(self.current(pid))
            status, attrs = project(current)
            if profile.model.technology == "fdm":
                self.rolls.decorate(pid, attrs)
            if (status == "online" and profile.model.technology == "resin"
                    and attrs.get("job_state") in ACTIVE | {"paused"}):
                job = self.jobs.get(pid, {})
                volume = self._resin_volume(job)
                if volume is not None:
                    attrs["resin_ml"] = volume
            attrs["device_profile"] = profile.describe(current, attrs, status == "online")
            if camera := self.camera_view(pid):
                preview = self.files.job_preview(pid)
                if preview:
                    camera["job"] = preview["key"]
                attrs["native_camera"] = camera
            if status == "online":
                if wb := self._workbench_view(pid, current):
                    attrs["workbench"] = wb
                if controls := self.ace_view(pid):
                    attrs["ace_control"] = controls
                if controls := self.hardware_view(pid):
                    attrs["hardware_control"] = controls
                state = attrs.get("job_state")
                if pid in self._last_result:
                    attrs["last_job_result"] = self._last_result[pid]
                if state in ACTIVE or state == "paused":
                    if mode := _value(current, "print_speed_mode"):
                        attrs["job_speed_mode"] = mode_title(mode, self.jobs.get(pid, {}).get("print_speed_model_des"))
                    if state == "paused" or not attrs.get("job_time_remaining"):
                        attrs.pop("job_eta", None)
                else:
                    attrs.pop("job_eta", None)
                if "job_eta" not in attrs:
                    attrs.pop("job_eta_source", None)
            self._snapshots[pid] = status, attrs
        return self._snapshots[pid]

    def current(self, pid):
        if self.cloud_status not in {"connected", "partial"} and time.monotonic() - self._updates.get(pid, -1000) > 180:
            return {}
        values = self.values.get(pid, {})
        if self.profile(pid).model.codec != KOBRA_X:
            return values
        result = values.copy()
        for key in DRYING_KEYS:
            if (recent := self._recent.get(pid, {}).get(key)) and values.get(key) is recent[1]:
                stamp, dry = recent
                result[key] = dry.elapsed(time.monotonic() - stamp)
        return result

    @callback
    def _schedule_drying(self):
        """Refresh only local displays at minute boundaries, never poll a printer."""
        now = time.monotonic()
        due = None
        for pid, recent in self._recent.items():
            if self.profile(pid).model.codec != KOBRA_X or _value(self.values.get(pid, {}), "printer_online") != "on":
                continue
            for key in DRYING_KEYS:
                if key not in recent:
                    continue
                stamp, dry = recent[key]
                if dry.active and dry.remaining and now < stamp + dry.remaining * 60:
                    tick = stamp + ((now - stamp) // 60 + 1) * 60
                    due = tick if due is None else min(due, tick)
        if due == self._drying_due:
            return
        if self._cancel_drying:
            self._cancel_drying()
            self._cancel_drying = None
        self._drying_due = due
        if due is not None:
            self._cancel_drying = async_call_later(self.hass, max(0.1, due - now), self._drying_tick)

    @callback
    def _drying_tick(self, now):
        self._drying_due = self._cancel_drying = None
        self._notify()

    @callback
    def _notify(self):
        if not self._closed:
            if self.health.last:
                self.health.observe()
            self._record_status()
            self._schedule_poll()
            self._schedule_drying()
            self._snapshots.clear()
            for listener in tuple(self.listeners):
                listener()
