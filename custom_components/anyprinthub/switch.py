"""Optional per-box automatic refill and manual MQTT connection."""

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory

from . import ace
from .monitor import Monitor, discover


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.data.get("profile") != "web":
        keys = {prefix + "multi_color_box_runout_refill": ace.GROUPS[box]
                for box, prefix in enumerate(("", "secondary_"))}
        discover(hass, entry, async_add_entities, Refill, keys, keys)
    if entry.runtime_data.mqtt_enabled and entry.runtime_data.mqtt_mode in ("online", "print", "drying"):
        async_add_entities([ManualMqtt(entry)])


class Refill(Monitor, SwitchEntity):
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:autorenew"

    def _refresh(self):
        self._box = int(self._key.startswith("secondary_"))
        attrs = self._runtime.snapshot(self._pid)[1]
        view = attrs.get("ace_control", {})
        self._revision = view.get("revision")
        group = attrs.get("filament", {}).get(ace.GROUPS[self._box], {})
        self._attr_is_on = group.get("auto_feed")
        self._attr_available = bool(view.get("boxes", {}).get(str(self._box), {}).get("refill"))

    async def _set(self, enabled):
        if self.is_on is not enabled:
            await self._runtime.control_ace(self._pid, self._box, "refill", {"enabled": enabled}, self._revision)

    async def async_turn_on(self, **kwargs):
        await self._set(True)

    async def async_turn_off(self, **kwargs):
        await self._set(False)


class ManualMqtt(SwitchEntity):
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "manual_mqtt_connection_enabled"
    _attr_name = "AnyPrintHub keep MQTT connected"

    def __init__(self, entry):
        self._runtime = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_manual_mqtt_connection_enabled"

    @property
    def is_on(self):
        return self._runtime.manual_mqtt

    async def async_turn_on(self, **kwargs):
        await self._runtime.manage_mqtt(manual=True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs):
        await self._runtime.manage_mqtt(manual=False)
        self.async_write_ha_state()
