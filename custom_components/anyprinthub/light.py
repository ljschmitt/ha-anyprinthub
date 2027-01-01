"""Individually opt-in HA lights. Never assume a successful power change."""

from homeassistant.components.light import ColorMode, LightEntity

from .hardware import LIGHTS
from .monitor import Monitor, discover


async def async_setup_entry(hass, entry, async_add_entities):
    discover(hass, entry, async_add_entities, PrinterLight, {k: k for k in LIGHTS}, LIGHTS)


class PrinterLight(Monitor, LightEntity):
    _attr_entity_registry_enabled_default = False
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_color_mode = ColorMode.ONOFF

    def _refresh(self):
        view = self._runtime.snapshot(self._pid)[1].get("hardware_control", {})
        item = view.get("items", {}).get(self._key, {})
        self._revision = view.get("revision")
        self._attr_is_on = item.get("current")
        self._attr_available = bool(item) and not item.get("locked")

    async def async_turn_on(self, **kwargs):
        if self.is_on is not True:
            await self._runtime.adjust(self._pid, self._key, True, self._revision)

    async def async_turn_off(self, **kwargs):
        if self.is_on is not False:
            await self._runtime.adjust(self._pid, self._key, False, self._revision)
