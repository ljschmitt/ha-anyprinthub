"""Shared per-printer HA entity lifecycle and capability discovery."""

from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er


def discover(hass, entry, add, factory, keys, optional):
    """Add optional readings only after observation, including after a hot plug."""
    runtime = entry.runtime_data
    registry = er.async_get(hass)
    known = {row.unique_id for row in er.async_entries_for_config_entry(registry, entry.entry_id)}
    pending = {pid: dict(keys) for pid in entry.data["printers"]}

    @callback
    def refresh():
        entities = []
        for pid, candidates in pending.items():
            _, attrs = runtime.snapshot(pid)
            for key, source in list(candidates.items()):
                observed = (source in attrs or source in attrs.get("filament", {})
                            or source in attrs.get("workbench", {}).get("firmware", {})
                            or source in attrs.get("hardware_control", {}).get("items", {}))
                if f"{entry.entry_id}_{pid}_{key}" not in known:
                    if not runtime.profile(pid).permits(key, observed) or (key in optional and not observed):
                        continue
                entities.append(factory(entry, pid, key))
                del candidates[key]
        if entities:
            add(entities)

    refresh()
    runtime.listeners.add(refresh)
    entry.async_on_unload(lambda: runtime.listeners.discard(refresh))


class Monitor:
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry, pid, key):
        self._runtime = entry.runtime_data
        self._pid = pid
        self._key = key
        self._attr_device_info = self._runtime.device_info(pid)
        self._attr_unique_id = f"{entry.entry_id}_{pid}_{key}"
        self._attr_translation_key = key

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._runtime.listeners.add(self._update)
        self.async_on_remove(lambda: self._runtime.listeners.discard(self._update))
        self._refresh()

    @callback
    def _update(self):
        before = self.available, self.state
        self._refresh()
        if before != (self.available, self.state):
            self.async_write_ha_state()
