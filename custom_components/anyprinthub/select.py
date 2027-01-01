"""Explicit hardware profile selection. Defaults to disabled for automations."""

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory

from .hardware import PROFILES
from .monitor import Monitor, discover


async def async_setup_entry(hass, entry, async_add_entities):
    discover(hass, entry, async_add_entities, HardwareSelect, {k: k for k in PROFILES}, PROFILES)


class HardwareSelect(Monitor, SelectEntity):
    _attr_entity_registry_enabled_default = False
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry, pid, key):
        super().__init__(entry, pid, key)
        self._attr_options = list(PROFILES[key])
        self._attr_icon = "mdi:printer-3d-nozzle" if key == "nozzle_selection" else "mdi:layers-outline"

    def _refresh(self):
        view = self._runtime.snapshot(self._pid)[1].get("hardware_control", {})
        item = view.get("items", {}).get(self._key, {})
        self._revision = view.get("revision")
        self._attr_options = list(item.get("options", ()))
        self._attr_current_option = item.get("current")
        self._attr_available = bool(item) and not item.get("locked")

    async def async_select_option(self, option):
        if option != self.current_option:
            await self._runtime.adjust(self._pid, self._key, option, self._revision)
