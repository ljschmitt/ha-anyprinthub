"""Report vendor firmware versions and OTA progress. No install action."""
from homeassistant.components.update import UpdateDeviceClass, UpdateEntity, UpdateEntityFeature
from homeassistant.core import callback

from .monitor import Monitor, discover

TARGETS = {"fw_version": "printer", "multi_color_box_fw_version": "ace0",
           "secondary_multi_color_box_fw_version": "ace1"}


async def async_setup_entry(hass, entry, async_add_entities):
    discover(hass, entry, async_add_entities, Firmware, TARGETS, TARGETS)


class Firmware(Monitor, UpdateEntity):
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = UpdateEntityFeature.PROGRESS

    def _refresh(self):
        _, attrs = self._runtime.snapshot(self._pid)
        data = attrs.get("workbench", {}).get("firmware", {}).get(TARGETS[self._key], {})
        self._attr_installed_version = data.get("current")
        self._attr_available = bool(self._attr_installed_version)
        self._attr_latest_version = (data.get("target") if data.get("needed") is not False
                                     else self._attr_installed_version)
        self._attr_in_progress = data.get("stage") in ("download", "install")
        self._attr_update_percentage = data.get("progress") if self._attr_in_progress else None

    @callback
    def _update(self):
        before = self._status()
        self._refresh()
        if self._status() != before:
            self.async_write_ha_state()

    def _status(self):
        return self.available, self.installed_version, self.latest_version, self.in_progress, self.update_percentage
