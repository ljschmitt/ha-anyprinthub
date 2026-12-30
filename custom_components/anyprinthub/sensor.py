"""One event-driven summary per observed printer, without copying its device."""

from collections.abc import Callable

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, CONF_DEVICE_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event

from .observer import SOURCE, bindings
from .snapshot import Reading, project


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([PrinterStatus(entry)])


class PrinterStatus(SensorEntity):
    """Keep the original entity IDs and all printer settings untouched."""

    _attr_should_poll = False
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["online", "offline"]
    _attr_translation_key = "printer_status"

    def __init__(self, entry: ConfigEntry) -> None:
        self._attr_unique_id = f"{entry.entry_id}_printer_status"
        self._attr_name = f"AnyPrintHub {entry.title}"
        self._device_id = entry.data[CONF_DEVICE_ID]
        self._sources: dict[str, str] = {}
        self._unsubscribe: Callable[[], None] | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._bind()
        self._refresh()
        self.async_on_remove(self._unbind)
        self.async_on_remove(
            self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_update)
        )

    @callback
    def _unbind(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    @callback
    def _bind(self) -> None:
        self._unbind()
        self._sources = bindings(self.hass, self._device_id)
        if self._sources:
            self._unsubscribe = async_track_state_change_event(
                self.hass, list(self._sources.values()), self._state_update
            )

    @callback
    def _registry_update(self, event) -> None:
        entity_id = event.data["entity_id"]
        old_id = event.data.get("changes", {}).get("entity_id")
        known = self._sources.values()
        if entity_id not in known and old_id not in known:
            row = er.async_get(self.hass).async_get(entity_id)
            if not row or row.platform != SOURCE or row.device_id != self._device_id:
                return
        self._bind()
        self._state_update(event)

    @callback
    def _state_update(self, event) -> None:
        self._refresh()
        self.async_write_ha_state()

    @callback
    def _refresh(self) -> None:
        readings = {}
        for key, entity_id in self._sources.items():
            state = self.hass.states.get(entity_id)
            if state is not None:
                readings[key] = Reading(state.state, state.attributes.get(ATTR_UNIT_OF_MEASUREMENT))
        status, attributes = project(readings)
        self._attr_available = status is not None
        self._attr_native_value = status
        self._attr_extra_state_attributes = attributes
