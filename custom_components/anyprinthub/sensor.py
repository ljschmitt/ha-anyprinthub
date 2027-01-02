"""Printer summary and actual transport readiness for dashboard and diagnostics."""

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er

from .capabilities import RESIN
from .monitor import Monitor, discover
from .snapshot import METRICS
from .telemetry import ACTIVE, PREPARATION, TERMINAL
from .spools import SOURCES


async def async_setup_entry(hass, entry, async_add_entities):
    entities = []
    for pid in entry.data["printers"]:
        entities.append(PrinterStatus(entry, pid))
        entities.append(Compatibility(entry, pid, "current_status"))
        if entry.data.get("profile") != "web":
            entities.extend(FileCount(entry, pid, "file_list_" + key) for key in ("local", "udisk", "cloud"))
            entities.extend(Compatibility(entry, pid, "v1_file_list_" + key)
                            for key in ("local", "udisk", "cloud"))
    async_add_entities(entities)
    discover(hass, entry, async_add_entities, SpoolSensor, {key: key for key in SOURCES}, SOURCES)
    discover(hass, entry, async_add_entities, Measurement, SOURCES_BY_KEY, OPTIONAL)


class PrinterEntity(SensorEntity):
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(self, entry, pid, key):
        self._runtime = entry.runtime_data
        self._attr_device_info = self._runtime.device_info(pid)
        self._pid = pid
        self._attr_unique_id = f"{entry.entry_id}_{pid}_{key}"
        self._attr_translation_key = key
        self._refresh()

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._runtime.listeners.add(self._update)
        self.async_on_remove(lambda: self._runtime.listeners.discard(self._update))
        self._refresh()

    @callback
    def _update(self):
        self._refresh()
        self.async_write_ha_state()


class SpoolSensor(PrinterEntity):
    _attr_has_entity_name = True
    _attr_options = ["active", "inactive"]
    _attr_icon = "mdi:printer-3d-nozzle-outline"

    def _refresh(self):
        status, attrs = self._runtime.snapshot(self._pid)
        group = attrs.get("filament", {}).get(self._attr_translation_key)
        self._attr_available = status == "online" and bool(group)
        self._attr_native_value = "active" if group else "inactive"
        self._attr_extra_state_attributes = {
            "anyprinthub_spool": self._attr_translation_key,
            "spool_info": [], "loaded_slot": None, **(group or {}),
        }


class Compatibility(Monitor, SensorEntity):
    """Expose the V1 state vocabulary without changing V2 state types."""
    _unrecorded_attributes = frozenset({"file_info"})

    def _refresh(self):
        if self._key == "current_status":
            status, attrs = self._runtime.snapshot(self._pid)
            busy = attrs.get("job_state") in ACTIVE | {"paused"} or attrs.get("work_state") == "busy"
            self._attr_native_value = ("unknown" if status != "online" else "busy" if busy else
                                       "available" if attrs.get("work_state") == "free" else "unknown")
            return
        source = self._key.removeprefix("v1_file_list_").replace("udisk", "usb")
        data = self._runtime.files.counts.get((self._pid, source))
        self._attr_native_value = "loaded" if data is not None else "not loaded"
        self._attr_extra_state_attributes = {
            "file_info": data.get("file_info") if data else None,
            "truncated": bool(data and (data.get("more") or data.get("info_truncated"))),
        }

    @callback
    def _update(self):
        before = self.native_value, self.extra_state_attributes
        self._refresh()
        if before != (self.native_value, self.extra_state_attributes):
            self.async_write_ha_state()


class FileCount(Monitor, SensorEntity):
    """Report root counts and, only with explicit opt-in, a bounded list of file names."""
    _attr_icon = "mdi:folder-outline"

    def _refresh(self):
        source = self._key.removeprefix("file_list_").replace("udisk", "usb")
        data = self._runtime.files.counts.get((self._pid, source), {})
        self._attr_native_value = data.get("files")
        self._attr_extra_state_attributes = {k: v for k, v in data.items() if k not in ("files", "file_info", "info_truncated")}

    @callback
    def _update(self):
        before = self.native_value, self.extra_state_attributes
        self._refresh()
        if before != (self.native_value, self.extra_state_attributes):
            self.async_write_ha_state()


class PrinterStatus(PrinterEntity):
    _previous_job = None

    @callback
    def _update(self):
        previous = self.extra_state_attributes
        was_online = self.native_value == "online"
        self._refresh()
        attrs = self.extra_state_attributes
        if was_online and self.native_value == "online":
            before = previous.get("workbench", {})
            after = attrs.get("workbench", {})
            code = after.get("issue", {}).get("code")
            if code and code != before.get("issue", {}).get("code"):
                self._runtime.notice(self._pid, "printer_error", code=code)
            if (before.get("filament") == "on" and after.get("filament") == "off"
                    and attrs.get("job_state") in {"printing", "paused"}):
                self._runtime.notice(self._pid, "filament_missing")
            for box, key in enumerate(("dry_status_is_drying", "secondary_dry_status_is_drying"), 1):
                if previous.get(key) is True and attrs.get(key) is False:
                    self._runtime.notice(self._pid, "drying_ended", box=box)
        if previous.get("mqtt_ready") is True and attrs.get("mqtt_status") in (
                "disconnected", "timeout", "refused", "tls_failed", "tls_rejected"):
            self._mqtt_lost = True
            self._runtime.notice(self._pid, "mqtt_lost")
        elif getattr(self, "_mqtt_lost", False) and attrs.get("mqtt_ready") is True:
            self._mqtt_lost = False
            self._runtime.notice(self._pid, "mqtt_restored")
        self._job_event()
        feed = self._runtime.notices.get(self._pid)
        if feed:
            attrs["notifications"] = list(feed)
        self.async_write_ha_state()

    def _job_event(self):
        if self.native_value != "online":
            return
        attrs = self.extra_state_attributes
        state = attrs.get("job_state")
        if state not in ACTIVE | TERMINAL | {"paused", "idle"}:
            if attrs.get("work_state") != "free":
                return
            state = "idle"
        job = self._runtime._tracked.get(self._pid)
        previous = self._previous_job
        self._previous_job = job, state
        if not previous:
            return
        old, before = previous
        changed = old and job and old != job
        event = None
        if state in ACTIVE and (changed or before in TERMINAL | {"idle"}):
            event = "started"
        elif not changed and before in ACTIVE and state == "paused":
            event = "paused"
        elif not changed and before == "paused" and state in ACTIVE:
            event = "resumed"
        elif not changed and before in ACTIVE | {"paused"} and state in TERMINAL:
            event = state
        if event:
            self._runtime.notice(self._pid, event)
            self.hass.bus.async_fire("anyprinthub_print", {"type": event, "entity_id": self.entity_id})

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        if self.native_value == "online":
            self._previous_job = (self._runtime._tracked.get(self._pid), self.extra_state_attributes.get("job_state") or "idle")

    _attr_options = ["online", "offline"]
    _unrecorded_attributes = frozenset({"notifications", "filament", "job_name", "device_profile", "ace_control", "hardware_control"})

    def __init__(self, entry, pid):
        super().__init__(entry, pid, "printer_status")
        self._attr_name = f"AnyPrintHub {self._runtime.names[pid]}"

    def _refresh(self):
        runtime = self._runtime
        status, attrs = runtime.snapshot(self._pid)
        values = attrs.copy()
        self._attr_native_value = status
        values.update(anyprinthub=True, **runtime.connection_details(self._pid))
        image = er.async_get(runtime.hass).async_get_entity_id(
            "image", "anyprinthub", f"{runtime.entry.entry_id}_{self._pid}_job_image_url"
        )
        if image:
            values["job_image_entity"] = image
        if runtime.mqtt_code is not None:
            values["mqtt_code"] = runtime.mqtt_code
        if runtime.last_http_status is not None:
            values["http_status"] = runtime.last_http_status
        if runtime.last_server_code is not None:
            values["server_code"] = runtime.last_server_code
        self._attr_extra_state_attributes = values


STATES = ACTIVE | TERMINAL | {"paused", "idle"}
PHASES = STATES | PREPARATION | {"pausing", "resuming", "stopping"}
DRY = {prefix + "dry_status_" + field for prefix in ("", "secondary_")
       for field in ("target_temperature", "remaining_time", "total_duration")}
EXTRA = DRY | {"job_state", "job_phase", "job_eta", "job_name", "job_speed_mode", "last_job_result",
               "nozzle_material", "build_plate_type"}
SOURCES_BY_KEY = {**METRICS, **{key: key for key in EXTRA}}
OPTIONAL = DRY | {"ace_current_temperature", "secondary_ace_current_temperature", "ace_humidity",
                  "secondary_ace_humidity", "nozzle_material", "nozzle_diameter", "build_plate_type",
                  "box_fan_level", "aux_fan_speed_pct"}
OPTIONS = {"job_state": STATES, "job_phase": PHASES, "last_job_result": TERMINAL}
UNITS = {
    **{key: unit for key, (_, unit) in RESIN.items() if unit},
    "job_time_elapsed": "min", "job_time_remaining": "min", "total_print_time": "s",
    "total_material_used": "kg", "nozzle_diameter": "mm", "job_progress": "%",
    "print_speed_pct": "%", "fan_speed_pct": "%", "aux_fan_speed_pct": "%",
    "ace_humidity": "%", "secondary_ace_humidity": "%",
}
for key in SOURCES_BY_KEY:
    if key.endswith(("_temp", "_temperature")):
        UNITS[key] = "°C"
    elif key.endswith(("_remaining_time", "_total_duration")):
        UNITS[key] = "min"


class Measurement(Monitor, SensorEntity):
    """Independent sensors. Absent values stay unknown, real zeros are retained."""

    def __init__(self, entry, pid, key):
        super().__init__(entry, pid, key)
        self._attr_native_unit_of_measurement = unit = UNITS.get(key)
        self._attr_entity_registry_enabled_default = key not in {
            "nozzle_diameter", "build_plate_type", "nozzle_material",
        }
        if key in OPTIONS:
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = sorted(OPTIONS[key])
        elif key == "job_eta":
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
        elif unit == "°C":
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
        elif unit in ("s", "min"):
            self._attr_device_class = SensorDeviceClass.DURATION
        elif key.endswith("_humidity"):
            self._attr_device_class = SensorDeviceClass.HUMIDITY
        self._refresh()

    def _refresh(self):
        status, attrs = self._runtime.snapshot(self._pid)
        self._attr_available = status == "online"
        key = self._key
        value = attrs.get(SOURCES_BY_KEY[key])
        self._attr_available = (self._attr_available and self._runtime.profile(self._pid).permits(key, value is not None)
                                and (key not in OPTIONAL or value is not None))
        if key in ("job_state", "job_phase") and not value and attrs.get("work_state") == "free":
            value = "idle"
        if key in ("job_eta", "job_time_remaining"):
            source = attrs.get("job_eta_source")
            self._attr_extra_state_attributes = {"source": source} if source and value is not None else {}
        if key == "job_eta" and value:
            value = datetime.fromisoformat(value)
        self._attr_native_value = value
