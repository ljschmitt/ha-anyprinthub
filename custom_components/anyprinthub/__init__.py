"""Independent AnyPrintHub account entries."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

DOMAIN = "anyprinthub"
PLATFORMS = ("sensor", "binary_sensor", "button", "switch", "image", "light", "select", "update")


def storage(hass: HomeAssistant) -> Path:
    return Path(hass.config.path(".storage", DOMAIN))


def cooldowns(hass: HomeAssistant) -> dict:
    """Keep only unexpired monotonic deadlines in HA memory across reloads."""
    deadlines = hass.data.setdefault(DOMAIN, {}).setdefault("cooldowns", {})
    now = time.monotonic()
    for key in list(deadlines):
        if deadlines[key] <= now:
            del deadlines[key]
    return deadlines


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    from .services import register

    register(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    from homeassistant.exceptions import ConfigEntryError

    from .frontend import register_card, register_panel, remove_panel
    from .runtime import Runtime

    if "account" not in entry.data:
        raise ConfigEntryError("Remove this obsolete AnyPrintHub observer and add a new account.")
    runtime = Runtime(hass, entry)
    entry.runtime_data = runtime
    try:
        await runtime.setup()
        await register_card(hass)
        await register_panel(hass, entry)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        runtime.start()
    except BaseException:
        remove_panel(hass, entry)
        await runtime.shutdown()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    from .frontend import remove_panel

    if await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        remove_panel(hass, entry)
        await entry.runtime_data.shutdown()
        return True
    return False
