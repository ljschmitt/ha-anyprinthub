"""Native Home Assistant actions for the current FDM job."""

import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import DOMAIN, hardware

# Keep the V1 action and value names. Only HA's single-device picker selects a target.
ACTIONS = {
    "change_print_speed_mode": (hardware.SPEED, "speed_mode", 255),
    "change_print_target_nozzle_temperature": ("target_nozzle_temp", "temperature", 350),
    "change_print_target_hotbed_temperature": ("target_hotbed_temp", "temperature", 150),
    "change_print_fan_speed": ("fan_speed_pct", "speed", 100),
    "change_print_aux_fan_speed": ("aux_fan_speed_pct", "speed", 100),
    "change_print_box_fan_speed": ("box_fan_level", "speed", 100),
}


def _invalid(key, **placeholders):
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=key,
        translation_placeholders=placeholders or None,
    )


def _target(hass, device_id, user):
    devices = dr.async_get(hass)
    registry = er.async_get(hass)
    device = devices.async_get(device_id, include_composite_devices=False)
    if not device or device.disabled:
        raise _invalid("printer_unavailable")
    entry = hass.config_entries.async_get_entry(device.config_entry_id)
    if not entry or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        raise _invalid("printer_unavailable")
    matches = [pid for pid in entry.data["printers"] if (DOMAIN, f"{entry.entry_id}_{pid}") in device.identifiers]
    if len(matches) != 1:
        raise _invalid("printer_unavailable")
    pid = matches[0]
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
    row = registry.async_get(entity_id) if entity_id else None
    if not row or row.disabled or row.device_id != device_id or row.config_entry_id != entry.entry_id:
        raise _invalid("printer_unavailable")
    runtime = entry.runtime_data

    def authorized():
        if user is not None and (not user.is_active or not all(
            user.permissions.check_entity(row.entity_id, policy) for policy in (POLICY_READ, POLICY_CONTROL)
        )):
            raise Unauthorized(user_id=user.id)
        return (entry.state is ConfigEntryState.LOADED and getattr(entry, "runtime_data", None) is runtime
                and pid in entry.data["printers"] and not runtime._closed
                and devices.async_get(device_id) is device and registry.async_get(row.entity_id) is row
                and hass.states.get(row.entity_id) is not None)

    if not authorized():
        raise _invalid("printer_unavailable")
    return runtime, pid, authorized


def register(hass):
    """Register once per integration, including when a printer is temporarily unavailable."""
    async def handle(call):
        user = None
        if call.context.user_id is not None:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None:
                raise Unauthorized(context=call.context)
        runtime, pid, authorized = _target(hass, call.data["device_id"], user)
        action, field, maximum = ACTIONS[call.service]
        value = hardware.integer(call.data[field], maximum)
        if value is None:
            raise _invalid("setting_range", minimum="0", maximum=str(maximum))
        if (runtime.api.profile not in ("android", "slicer") or runtime.cloud_status != "connected"
                or runtime.snapshot(pid)[0] != "online"):
            raise _invalid("printer_unavailable")
        model = runtime.profile(pid).model
        if model.technology != "fdm" or model.conflict:
            raise _invalid("setting_unavailable")
        view = runtime.hardware_view(pid)
        if not view:
            raise _invalid("setting_unavailable")
        if not view["printing"]:
            raise _invalid("print_required")
        item = view["items"].get(action)
        if not item:
            raise _invalid("setting_unavailable")
        if lock := item.get("locked"):
            raise _invalid("setting_pending" if lock == "waiting" else "printer_unavailable")
        if action == hardware.SPEED:
            if str(value) not in item["options"]:
                raise _invalid("setting_modes", modes=", ".join(item["options"]))
        elif not item["min"] <= value <= item["max"]:
            raise _invalid("setting_range", minimum=str(item["min"]), maximum=str(item["max"]))

        status = "already_reported"
        if item["current"] != value:
            await runtime.adjust(pid, action, value, view["revision"], authorized)
            status = "accepted"
        if call.return_response:
            return {"status": status, field: value}
        return None

    for name, (_, field, _) in ACTIONS.items():
        hass.services.async_register(
            DOMAIN, name, handle,
            schema=vol.Schema({vol.Required("device_id"): vol.All(str, vol.Length(min=1)),
                               vol.Required(field): vol.Any(int, float, str)}),
            supports_response=SupportsResponse.OPTIONAL,
        )
