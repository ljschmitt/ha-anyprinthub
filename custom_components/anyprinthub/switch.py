"""Temporarily hold the approved print-only MQTT connection open."""

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.runtime_data.mqtt_enabled and entry.options.get("print_only"):
        async_add_entities([ManualMqtt(entry)])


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
