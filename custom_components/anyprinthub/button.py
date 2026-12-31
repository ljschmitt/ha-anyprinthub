"""V1 print controls. Each must be explicitly enabled for a selected printer."""

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory

from .cloud import PRINT_ACTIONS


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.data.get("profile") == "web":
        return
    if entry.runtime_data.mqtt_enabled:
        async_add_entities([RefreshMqtt(entry)])
    async_add_entities(
        PrintButton(entry, pid, action)
        for pid in entry.data["printers"] for action in PRINT_ACTIONS
    )


class RefreshMqtt(ButtonEntity):
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "refresh_mqtt_connection"
    _attr_name = "AnyPrintHub refresh MQTT connection"

    def __init__(self, entry):
        self._runtime = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_refresh_mqtt_connection"

    @property
    def available(self):
        return self._runtime.mqtt_enabled and self._runtime.broker is not None

    async def async_added_to_hass(self):
        self._runtime.listeners.add(self.async_write_ha_state)
        self.async_on_remove(lambda: self._runtime.listeners.discard(self.async_write_ha_state))

    async def async_press(self):
        await self._runtime.manage_mqtt()


class PrintButton(ButtonEntity):
    _attr_should_poll = False
    _attr_entity_registry_enabled_default = False

    def __init__(self, entry, pid, action):
        self._runtime = entry.runtime_data
        self._attr_device_info = self._runtime.device_info(pid)
        self._pid = pid
        self._action = action
        self._attr_unique_id = f"{entry.entry_id}_{pid}_{action}"
        self._attr_translation_key = action
        self._attr_name = f"AnyPrintHub {self._runtime.names[pid]} {action.replace('_', ' ')}"

    @property
    def available(self):
        return self._runtime.can_control(self._pid, self._action)

    async def async_added_to_hass(self):
        self._runtime.listeners.add(self.async_write_ha_state)
        self.async_on_remove(lambda: self._runtime.listeners.discard(self.async_write_ha_state))

    async def async_press(self):
        await self._runtime.control(self._pid, self._action)
