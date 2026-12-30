"""Independent AnyPrintHub account entries."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

DOMAIN = "anyprinthub"
PLATFORMS = ("sensor",)


def storage(hass: HomeAssistant) -> Path:
    return Path(hass.config.path(".storage", DOMAIN))


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    from homeassistant.exceptions import ConfigEntryError

    from .frontend import register_card
    from .runtime import Runtime

    if "account" not in entry.data:
        raise ConfigEntryError("Remove this obsolete AnyPrintHub observer and add a new account.")
    runtime = Runtime(hass, entry)
    entry.runtime_data = runtime
    try:
        await runtime.setup()
        await register_card(hass)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        runtime.start()
    except BaseException:
        await runtime.shutdown()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.shutdown()
        return True
    return False
