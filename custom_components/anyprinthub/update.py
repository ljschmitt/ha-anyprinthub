"""Report vendor firmware versions and OTA progress. User-bound approvals for HA installs."""
from homeassistant.components.update import UpdateDeviceClass, UpdateEntity, UpdateEntityFeature
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError

from .cloud import CloudError

from .monitor import Monitor, discover

TARGETS = {"fw_version": "printer", "multi_color_box_fw_version": "ace0",
           "secondary_multi_color_box_fw_version": "ace1"}


async def async_setup_entry(hass, entry, async_add_entities):
    discover(hass, entry, async_add_entities, Firmware, TARGETS, TARGETS)


class Firmware(Monitor, UpdateEntity):
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = UpdateEntityFeature.PROGRESS | UpdateEntityFeature.INSTALL

    async def async_install(self, version, backup, **kwargs):
        rt = self._runtime
        unit = TARGETS[self._key]
        context = self._context
        user = await self.hass.auth.async_get_user(context.user_id) if context and context.user_id else None
        arm = rt.firmware.native.get(self._pid)
        if (not user or not user.is_active or not user.is_admin or version is not None or backup
                or not arm or arm[:2] != (unit, user.id)):
            raise HomeAssistantError(translation_domain="anyprinthub", translation_key="ota_approval")
        rt.firmware.native.pop(self._pid)
        try:
            await rt.firmware.request(self._pid, unit, user.id,
                                      lambda: user.is_active and user.is_admin and not rt._closed, arm[2])
        except (ValueError, KeyError, CloudError, TimeoutError):
            raise HomeAssistantError(translation_domain="anyprinthub", translation_key="ota_check") from None
        finally:
            rt._notify()

    def _refresh(self):
        _, attrs = self._runtime.snapshot(self._pid)
        data = attrs.get("workbench", {}).get("firmware", {}).get(TARGETS[self._key], {})
        self._attr_installed_version = data.get("current")
        self._attr_available = bool(self._attr_installed_version)
        self._attr_latest_version = (data.get("target") if data.get("needed") is not False
                                     else self._attr_installed_version)
        pending = self._runtime.firmware.pending.get(self._pid)
        self._attr_in_progress = (data.get("stage") in ("download", "install")
                                  or bool(pending and pending[0] == TARGETS[self._key]
                                          and data.get("stage") != "failed"))
        self._attr_update_percentage = data.get("progress") if self._attr_in_progress else None

    @callback
    def _update(self):
        before = self._status()
        self._refresh()
        if self._status() != before:
            self.async_write_ha_state()

    def _status(self):
        return self.available, self.installed_version, self.latest_version, self.in_progress, self.update_percentage
