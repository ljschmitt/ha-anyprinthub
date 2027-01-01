"""Passive automation triggers from confirmed transport and job states."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity

from .monitor import Monitor, discover
from .telemetry import ACTIVE, TERMINAL

DRY = {"dry_status_is_drying", "secondary_dry_status_is_drying"}
KEYS = DRY | {"filament_low", "printer_online", "mqtt_connection_active", "job_in_progress", "job_complete",
              "job_failed", "job_cancelled", "job_is_paused", "is_busy", "is_available"}


async def async_setup_entry(hass, entry, async_add_entities):
    discover(hass, entry, async_add_entities, Indicator, {key: key for key in KEYS}, DRY)


class Indicator(Monitor, BinarySensorEntity):
    def __init__(self, entry, pid, key):
        super().__init__(entry, pid, key)
        if key in ("printer_online", "mqtt_connection_active"):
            self._attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
        elif key == "filament_low":
            self._attr_device_class = BinarySensorDeviceClass.PROBLEM
            self._attr_icon = "mdi:alert-circle-outline"
        self._refresh()

    def _refresh(self):
        status, attrs = self._runtime.snapshot(self._pid)
        key = self._key
        state = attrs.get("job_state")
        work = attrs.get("work_state")
        active = state in ACTIVE or state == "paused"
        idle = state in TERMINAL or (not active and work == "free")
        self._attr_available = status == "online"
        if key == "mqtt_connection_active":
            self._attr_available = True
            value = self._runtime.printer_traffic(self._pid)["mqtt_subscribed"]
        elif key == "printer_online":
            self._attr_available = status is not None
            value = status == "online"
        elif key == "filament_low":
            levels = [slot["low"] for group in attrs.get("filament", {}).values()
                      for slot in group["spool_info"] if "low" in slot]
            value = any(levels) if levels else None
        elif key in DRY:
            value = attrs.get(key)
            self._attr_available = self._attr_available and value is not None
        elif key in ("is_busy", "is_available"):
            if active or work == "busy":
                value = key == "is_busy"
            elif work == "free":
                value = key == "is_available"
            else:
                value = None
        elif key in ("job_in_progress", "job_is_paused"):
            value = (active if key == "job_in_progress" else state == "paused") if active or idle else None
        else:
            outcome = {"job_complete": "finished", "job_cancelled": "cancelled", "job_failed": "failed"}
            last = attrs.get("last_job_result")
            value = last == outcome[key] if active or idle or last else None
        self._attr_is_on = value
