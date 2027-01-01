"""Printer summary and actual transport readiness for dashboard and diagnostics."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import callback

from .snapshot import project
from .spools import SOURCES, inventory


async def async_setup_entry(hass, entry, async_add_entities):
    entities = []
    for pid in entry.data["printers"]:
        entities.append(PrinterStatus(entry, pid))
        entities.extend(SpoolSensor(entry, pid, key) for key in SOURCES)
    async_add_entities(entities)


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
        readings = self._runtime.current(self._pid)
        online = readings.get("printer_online")
        self._attr_available = bool(online and online.value == "on")
        group = inventory(readings).get(self._attr_translation_key) if self._attr_available else None
        self._attr_native_value = "active" if group else "inactive"
        self._attr_extra_state_attributes = {
            "anyprinthub_spool": self._attr_translation_key,
            "spool_info": [], "loaded_slot": None, **(group or {}),
        }


class PrinterStatus(PrinterEntity):
    _attr_options = ["online", "offline"]
    _unrecorded_attributes = frozenset({"filament"})

    def __init__(self, entry, pid):
        super().__init__(entry, pid, "printer_status")
        self._attr_name = f"AnyPrintHub {self._runtime.names[pid]}"

    def _refresh(self):
        runtime = self._runtime
        status, values = project(runtime.current(self._pid))
        self._attr_native_value = status
        values.update(anyprinthub=True, **runtime.connection_details(self._pid))
        if runtime.mqtt_code is not None:
            values["mqtt_code"] = runtime.mqtt_code
        if runtime.last_http_status is not None:
            values["http_status"] = runtime.last_http_status
        if runtime.last_server_code is not None:
            values["server_code"] = runtime.last_server_code
        self._attr_extra_state_attributes = values
