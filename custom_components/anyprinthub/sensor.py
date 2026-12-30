"""Printer summary and actual transport readiness for dashboard and diagnostics."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import callback

from .snapshot import project


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(
        PrinterStatus(entry, pid) for pid in entry.data["printers"]
    )


class PrinterStatus(SensorEntity):
    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_translation_key = "printer_status"

    def __init__(self, entry, pid):
        self._attr_options = ["online", "offline"]
        self._runtime = entry.runtime_data
        self._pid = pid
        self._attr_unique_id = f"{entry.entry_id}_{pid}_printer_status"
        self._attr_name = f"AnyPrintHub {self._runtime.names[pid]}"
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

    def _refresh(self):
        runtime = self._runtime
        status, values = project(runtime.current(self._pid))
        self._attr_native_value = status
        values.update(
            anyprinthub=True,
            cloud_status=runtime.cloud_status,
            mqtt_status=runtime.mqtt_status,
            mqtt_ready=runtime.mqtt_status == "ready",
        )
        if runtime.mqtt_code is not None:
            values["mqtt_code"] = runtime.mqtt_code
        if runtime.last_http_status is not None:
            values["http_status"] = runtime.last_http_status
        if runtime.last_server_code is not None:
            values["server_code"] = runtime.last_server_code
        self._attr_extra_state_attributes = values
