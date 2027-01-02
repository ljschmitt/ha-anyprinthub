"""Optional print and drying controls for each selected printer."""

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError

from .cloud import CloudError

from . import ace
from .cloud import PRINT_ACTIONS
from .monitor import Monitor, discover


async def async_setup_entry(hass, entry, async_add_entities):
    if entry.data.get("profile") == "web":
        return
    keys = {prefix + name: ace.GROUPS[box]
            for box, prefix in enumerate(("", "secondary_"))
            for name in ("drying_stop", *(f"drying_start_preset_{n}" for n in range(1, 5)))}
    discover(hass, entry, async_add_entities, DryButton, keys, keys)
    if entry.runtime_data.mqtt_enabled:
        async_add_entities([RefreshMqtt(entry)])
    async_add_entities(
        ReadButton(entry, pid, key) for pid in entry.data["printers"]
        for key in ("request_file_list_cloud", "request_file_list_local", "request_file_list_udisk", "request_ace_info")
        if key == "request_file_list_cloud" or entry.runtime_data.mqtt_enabled
    )
    async_add_entities(
        PrintButton(entry, pid, action)
        for pid in entry.data["printers"] for action in PRINT_ACTIONS
    )


class ReadButton(Monitor, ButtonEntity):
    _attr_icon = "mdi:refresh"

    def _refresh(self):
        rt = self._runtime
        self.source = self._key.removeprefix("request_file_list_").replace("udisk", "usb")
        self._attr_available = ((self._pid, "material") in rt._query_targets(manual=True)
                                if self._key == "request_ace_info" else rt.files.ready_source(self._pid, self.source))

    async def async_press(self):
        try:
            if self._key == "request_ace_info":
                await self._runtime.refresh_material(self._pid)
            else:
                await self._runtime.files.refresh_root(self._pid, self.source)
        except (CloudError, TimeoutError, ValueError) as err:
            raise HomeAssistantError(translation_domain="anyprinthub", translation_key="read_failed") from err


class DryButton(Monitor, ButtonEntity):
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:heat-wave"

    def _refresh(self):
        self._box = int(self._key.startswith("secondary_"))
        self._action = "stop" if self._key.endswith("stop") else "dry"
        view = self._runtime.snapshot(self._pid)[1].get("ace_control", {})
        self._revision = view.get("revision")
        self._args = {} if self._action == "stop" else view.get("presets", [None] * 4)[int(self._key[-1]) - 1]
        self._attr_available = ace.allowed(view, self._box, self._action, self._args)

    async def async_press(self):
        await self._runtime.control_ace(self._pid, self._box, self._action, self._args, self._revision)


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
