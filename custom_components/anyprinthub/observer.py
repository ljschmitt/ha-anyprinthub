"""Optional V1 data source. Registry identifiers stay local to Home Assistant."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .snapshot import KEYS

SOURCE = "anycubic_ha_integration"


def bindings(hass: HomeAssistant, device_id: str) -> dict[str, str]:
    """Match only enabled V1 entities on this exact device."""
    result = {}
    for entry in er.async_entries_for_device(er.async_get(hass), device_id):
        if entry.platform != SOURCE or entry.disabled_by is not None:
            continue
        key = entry.translation_key
        if key not in KEYS:
            continue
        expected = "binary_sensor" if key == "printer_online" else "sensor"
        if entry.domain == expected:
            result[key] = entry.entity_id
    return result


def printers(hass: HomeAssistant) -> dict[str, str]:
    """Offer devices with a registered status source, even if currently offline."""
    result = {}
    for device in dr.async_get(hass).devices.values():
        if device.disabled_by is not None:
            continue
        if not any(domain == SOURCE for domain, _ in device.identifiers):
            continue
        if "printer_online" in bindings(hass, device.id):
            result[device.id] = device.name_by_user or device.name or "Anycubic"
    return result
