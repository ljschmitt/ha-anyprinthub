"""Native HA actions, with explicit administrative operations for migration and resin."""

import re
import sqlite3

import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import DOMAIN, ace, archive, file_actions, hardware, spools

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


MATERIAL_ACTIONS = {"multi_color_box_set_slot_" + material.lower().replace(" ", "_"): material
                    for material in ace.MATERIALS}
FEED = "multi_color_box_filament_extrude"
RETRACT = "multi_color_box_filament_retract"


async def _ace_action(call, runtime, pid, authorized):
    data = call.data
    box = hardware.integer(data["box_id"], 1)
    slot = hardware.integer(data["slot_number"], 4)
    if box is None or not slot:
        raise _invalid("ace_target")
    args = {"slot": slot}
    if call.service in MATERIAL_ACTIONS:
        action = "edit"
        args.update(material=MATERIAL_ACTIONS[call.service], color=data["color"])
    elif call.service == FEED:
        action = "finish" if data["finished"] else "feed"
    else:
        action = "retract"
    if not ace.valid(action, box, args):
        raise _invalid("ace_target")
    view = runtime.ace_view(pid)
    if str(box) not in view.get("boxes", {}):
        raise _invalid("ace_missing")
    if action != "finish" and "waiting" in view:
        raise _invalid("setting_pending")
    if not ace.allowed(view, box, action, args):
        raise _invalid("ace_locked")
    status = "accepted"
    if action == "edit" and ace.matches(spools.inventory(runtime.current(pid))[ace.GROUPS[box]], None, action, args):
        status = "already_reported"
    else:
        await runtime.control_ace(pid, box, action, args, view["revision"], authorized)
    if call.return_response:
        return {"status": status, "box_id": box, "slot_number": slot, "action": action,
                "finish_required": action == "feed"}
    return None


RESIN_ACTIONS = {"change_print_" + key: key for key in hardware.RESIN_LIMITS}
COMPAT = {
    **{"v1_file_list_" + s: "file_list_" + s for s in ("local", "cloud", "udisk")},
    **{"file_list_" + s: "file_count_" + s for s in ("local", "cloud", "udisk")},
    "aux_fan_speed_pct": "print_aux_fan_speed", "box_fan_level": "print_box_fan_speed",
    "curr_hotbed_temp": "hotbed_temperature", "curr_nozzle_temp": "nozzle_temperature",
    "dry_status_is_drying": "drying_active", "dry_status_remaining_time": "drying_remaining_time",
    "dry_status_total_duration": "drying_total_duration", "fan_speed_pct": "fan_speed",
    "fw_version": "printer_firmware", "job_image_url": "job_preview", "job_z_thick": "job_z_thickness",
    "multi_color_box_fw_version": "ace_firmware", "secondary_ace_spools": "secondary_multi_color_box_spools",
    "target_hotbed_temp": "target_hotbed_temperature", "target_nozzle_temp": "target_nozzle_temperature",
}


def migration_plan(hass, runtime, pid, device_id, prefix):
    """Match only this V2 device. Never rename another integration or displace existing IDs."""
    registry = er.async_get(hass)
    base = f"{runtime.entry.entry_id}_{pid}_"
    rows = []
    for row in er.async_entries_for_config_entry(registry, runtime.entry.entry_id):
        if row.platform != DOMAIN or row.device_id != device_id or not row.unique_id.startswith(base):
            continue
        key = row.unique_id[len(base):]
        if not re.fullmatch("[a-z][a-z0-9_]*", key):
            continue
        target = f"{row.domain}.{prefix}_{COMPAT.get(key, key)}"
        state = ("unchanged" if target == row.entity_id else
                 "occupied" if registry.async_get(target) or hass.states.get(target) else "available")
        rows.append({"source": row.entity_id, "target": target, "state": state})
    return sorted(rows, key=lambda row: row["source"])


def _renames(path, scope, change=None):
    """Keep local rollback receipts, scoped to the same HA registry entry."""
    if not change and not path.exists():
        return {}
    with archive._database(path) as db:
        if not change and not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entity_renames'").fetchone():
            return {}
        db.execute("""CREATE TABLE IF NOT EXISTS entity_renames(
            scope TEXT, uid TEXT, original TEXT, target TEXT, PRIMARY KEY(scope,uid,target))""")
        if change:
            db.execute("INSERT OR REPLACE INTO entity_renames VALUES(?,?,?,?)", (scope, *change))
        return {(uid, target): original for uid, original, target in db.execute(
            "SELECT uid,original,target FROM entity_renames WHERE scope=?", (scope,))}


async def migrate(hass, runtime, pid, data, authorized):
    prefix = data["prefix"]
    if not re.fullmatch("[a-z0-9]+(?:_[a-z0-9]+)*", prefix):
        raise _invalid("migration_invalid")
    registry = er.async_get(hass)
    scope = runtime.history.scopes[pid]

    async def receipts(change=None):
        try:
            result = await runtime.history._db(_renames, scope, change)
        except (OSError, sqlite3.Error):
            raise _invalid("migration_invalid") from None
        if not authorized():
            raise Unauthorized
        return result

    def preview(saved):
        plan = migration_plan(hass, runtime, pid, data["device_id"], prefix)
        for row in plan:
            entity = registry.async_get(row["source"])
            original = saved.get((entity.id, row["source"]))
            if original:
                row["original"] = original
                row["can_restore"] = not (registry.async_get(original) or hass.states.get(original))
        return plan

    saved = await receipts()
    plan = preview(saved)
    if data["dry_run"]:
        return {"dry_run": True, "entities": plan}
    source, target = data.get("source"), data.get("target")
    row = next((r for r in plan if r["source"] == source), None)
    if data.get("confirmed") is not True or not row or not target:
        raise _invalid("migration_invalid")
    if data.get("undo"):
        if not row.get("can_restore") or target != row["original"]:
            raise _invalid("migration_invalid")
    else:
        if row["state"] != "available" or target != row["target"]:
            raise _invalid("migration_invalid")
        entity = registry.async_get(source)
        # Write before the rename. A receipt is usable only for this exact
        # registry entry at its new ID. Recheck all live state after I/O.
        await receipts((entity.id, source, target))
        if registry.async_get(source) is not entity or row not in preview(saved):
            raise _invalid("migration_invalid")
    registry.async_update_entity(source, new_entity_id=target)
    return {"dry_run": False, "previous": source, "current": target}


def register(hass):
    """Register once per integration, including when a printer is temporarily unavailable."""
    async def handle(call):
        user = None
        if call.context.user_id is not None:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None:
                raise Unauthorized(context=call.context)
        runtime, pid, authorized = _target(hass, call.data["device_id"], user)
        if call.service in RESIN_ACTIONS or call.service == "migrate_entity_ids":
            if user is None or not user.is_admin:
                raise Unauthorized(context=call.context)
            if call.service == "migrate_entity_ids":
                return await migrate(hass, runtime, pid, call.data, authorized)
            key = RESIN_ACTIONS[call.service]
            field = "layers" if key == "bottom_layers" else "time"
            value = hardware.resin_number(key, call.data[field])
            expected = hardware.resin_number(key, call.data["current"])
            if value is None or expected is None or call.data["confirmed"] is not True:
                raise _invalid("resin_invalid")
            view = runtime.hardware_view(pid)
            item = view.get("items", {}).get(key)
            if not item or item.get("current") != expected or item.get("locked"):
                raise _invalid("setting_changed")
            if expected != value:
                await runtime.adjust(pid, key, value, view["revision"], lambda: authorized() and user.is_admin)
            if call.return_response:
                return {"status": "accepted" if expected != value else "already_reported", field: value}
            return None
        if call.service in ("start_printer_diagnostics", "export_printer_diagnostics"):
            if user is not None and not user.is_admin:
                raise Unauthorized(context=call.context)
            report = (runtime.start_recording(pid) if call.service == "start_printer_diagnostics"
                      else runtime.export_status(pid))
            return report if call.return_response else None
        if call.service in file_actions.ACTIONS:
            if user is not None and not user.is_admin:
                raise Unauthorized(context=call.context)
            return await file_actions.execute(call, runtime, pid, lambda: authorized() and (user is None or user.is_admin))
        if call.service not in ACTIONS:
            return await _ace_action(call, runtime, pid, authorized)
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

    device = {vol.Required("device_id"): vol.All(str, vol.Length(min=1))}
    for name, key in RESIN_ACTIONS.items():
        fields = {**device, vol.Required("confirmed"): bool, vol.Required("current"): vol.Any(int, float, str),
                  vol.Required("layers" if key == "bottom_layers" else "time"): vol.Any(int, float, str)}
        hass.services.async_register(DOMAIN, name, handle, schema=vol.Schema(fields),
                                     supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "migrate_entity_ids", handle, schema=vol.Schema({
        **device, vol.Required("prefix"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Optional("dry_run", default=True): bool, vol.Optional("undo", default=False): bool, vol.Optional("confirmed"): bool,
        vol.Optional("source"): str, vol.Optional("target"): str,
    }), supports_response=SupportsResponse.ONLY)
    for name in ("start_printer_diagnostics", "export_printer_diagnostics"):
        hass.services.async_register(DOMAIN, name, handle, schema=vol.Schema(device),
                                     supports_response=SupportsResponse.OPTIONAL)
    for name in file_actions.ACTIONS:
        hass.services.async_register(DOMAIN, name, handle, schema=file_actions.schema(name, device),
                                     supports_response=SupportsResponse.OPTIONAL)

    common = {**device, vol.Required("box_id"): vol.Any(int, float, str),
              vol.Required("slot_number"): vol.Any(int, float, str)}
    for name in (*MATERIAL_ACTIONS, FEED, RETRACT):
        fields = common.copy()
        if name in MATERIAL_ACTIONS:
            fields[vol.Required("color")] = vol.All([int], vol.Length(min=3, max=3))
        elif name == FEED:
            fields[vol.Optional("finished", default=False)] = bool
        hass.services.async_register(DOMAIN, name, handle, schema=vol.Schema(fields),
                                     supports_response=SupportsResponse.OPTIONAL)

    for name, (_, field, _) in ACTIONS.items():
        hass.services.async_register(
            DOMAIN, name, handle,
            schema=vol.Schema({**device, vol.Required(field): vol.Any(int, float, str)}),
            supports_response=SupportsResponse.OPTIONAL,
        )
