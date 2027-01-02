"""Register the bundled card once for this Home Assistant instance."""

import asyncio
import hashlib
import json
from urllib.parse import urlencode
import sqlite3
from pathlib import Path

import aiohttp
import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.exceptions import HomeAssistantError
from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.helpers import config_validation as cv, entity_registry as er

from . import DOMAIN, ace, hardware, maintenance, rolls
from .cloud import CloudError
from .camera_relay import CameraView, reserve
from .transfer import UploadView

URL = "/anyprinthub-static/anyprinthub-card.js"
HARDWARE_IMAGE = "/anyprinthub-static/hardware.webp"


def _asset_version(path):
    root = path.parent
    assets = [*root.iterdir(), *root.joinpath("translations").glob("*.json")]
    hashes = {asset.relative_to(root).as_posix(): hashlib.sha256(asset.read_bytes()).hexdigest()
              for asset in assets if asset.suffix in {".js", ".py", ".json", ".yaml", ".webp", ".txt"}
              and not asset.is_symlink() and asset.is_file()}
    digest = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode())
    release = json.loads(path.with_name("manifest.json").read_text(encoding="utf-8"))["version"]
    return "?" + urlencode({"v": digest.hexdigest()[:16], "release": release})


async def register_card(hass):
    shared = hass.data.setdefault(DOMAIN, {})
    async with shared.setdefault("card_lock", asyncio.Lock()):
        if shared.get("card_registered"):
            return
        path = Path(__file__).with_name("anyprinthub-card.js")
        await hass.http.async_register_static_paths([
            StaticPathConfig(URL, str(path), cache_headers=False),
            *(StaticPathConfig("/anyprinthub-static/" + name, str(path.with_name(name)), cache_headers=False)
              for name in ("panel.js", "viewer.js", "agora-4.24.4.js", "kobra-3.webp", "kobra-x.webp")),
            StaticPathConfig(HARDWARE_IMAGE, str(path.with_name("hardware.webp")), cache_headers=False),
        ])
        hass.http.register_view(UploadView())
        hass.http.register_view(CameraView())
        shared["assets"] = await hass.async_add_executor_job(_asset_version, path)
        frontend.add_extra_js_url(hass, URL + shared["assets"])
        websocket_api.async_register_command(hass, websocket_history)
        websocket_api.async_register_command(hass, websocket_camera)
        websocket_api.async_register_command(hass, websocket_files)
        websocket_api.async_register_command(hass, websocket_spools)
        websocket_api.async_register_command(hass, websocket_ace)
        websocket_api.async_register_command(hass, websocket_hardware)
        websocket_api.async_register_command(hass, websocket_assistant)
        websocket_api.async_register_command(hass, websocket_preferences)
        shared["card_registered"] = True


async def register_panel(hass, entry):
    """One local sidebar entry across accounts. Leave unrelated panels alone."""
    shared = hass.data[DOMAIN]
    async with shared["card_lock"]:
        owners = shared.setdefault("panel_entries", set())
        if not owners:
            path = DOMAIN
            if frontend.async_panel_exists(hass, path):
                path = "anyprinthub-dashboard"
            if frontend.async_panel_exists(hass, path):
                return
            if "assets" not in shared:
                shared["assets"] = await hass.async_add_executor_job(
                    _asset_version, Path(__file__).with_name("anyprinthub-card.js"))
            await panel_custom.async_register_panel(
                hass, webcomponent_name="anyprinthub-panel", frontend_url_path=path,
                sidebar_title="AnyPrintHub", sidebar_icon="mdi:printer-3d-nozzle",
                module_url="/anyprinthub-static/panel.js" + shared["assets"], require_admin=False,
            )
            shared["panel"] = hass.data[frontend.DATA_PANELS][path]
        owners.add(entry.entry_id)


def remove_panel(hass, entry):
    shared = hass.data.get(DOMAIN, {})
    owners = shared.get("panel_entries", set())
    owners.discard(entry.entry_id)
    if not owners and (panel := shared.pop("panel", None)):
        path = panel.frontend_url_path
        if hass.data.get(frontend.DATA_PANELS, {}).get(path) is panel:
            frontend.async_remove_panel(hass, path)


def _control_target(hass, connection, msg, *, reading=False):
    entity_id = msg["entity_id"]
    registry = er.async_get(hass)
    row = registry.async_get(entity_id)
    entry = hass.config_entries.async_get_entry(row.config_entry_id) if row and row.config_entry_id else None
    runtime = getattr(entry, "runtime_data", None)

    def authorized():
        return (runtime and not runtime._closed and entry.domain == DOMAIN and entry.runtime_data is runtime
                and row.platform == DOMAIN and row.domain == "sensor" and registry.async_get(entity_id) is row
                and hass.states.get(entity_id) and (reading or msg.get("confirmed") is True)
                and all(connection.user.permissions.check_entity(entity_id, policy)
                        for policy in (POLICY_READ, POLICY_CONTROL)))

    if not authorized():
        connection.send_error(msg["id"], "unauthorized", "Control unavailable")
        return None
    pid = next((p for p in entry.data["printers"]
                if row.unique_id == f"{entry.entry_id}_{p}_printer_status"), None)
    if pid is None:
        connection.send_error(msg["id"], "not_found", "Printer unavailable")
        return None
    return entry, runtime, pid, authorized


@websocket_api.websocket_command({
    vol.Required("type"): "anyprinthub/camera",
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("revision"): vol.Match(r"^[0-9a-f]{32}$"),
    vol.Required("confirmed"): bool,
    vol.Optional("legacy", default=False): bool,
    vol.Optional("receiver", default=False): bool,
})
@websocket_api.async_response
async def websocket_camera(hass, connection, msg):
    """Reply only to the requesting admin. Never forward provider errors or raw order data."""
    if not connection.user.is_admin:
        connection.send_error(msg["id"], "unauthorized", "Administrator required")
        return
    target = _control_target(hass, connection, msg)
    if not target:
        return
    _, runtime, pid, authorize = target
    if runtime.camera_busy(pid):
        # No camera request was sent. Only this error permits a short client-side wait.
        connection.send_error(msg["id"], "camera_busy", "Cloud request in progress")
        return
    try:
        if msg["receiver"]:
            if msg["legacy"]:
                raise ValueError
            connection.send_result(msg["id"], reserve(
                hass, connection, runtime, pid, msg["revision"], authorize))
            return
        session = await runtime.open_camera(
            pid, msg["revision"], msg["legacy"], lambda: connection.user.is_admin and authorize()
        )
    except (CloudError, aiohttp.ClientError, OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        connection.send_error(msg["id"], "camera_unavailable", "Camera unavailable")
        return
    connection.send_result(msg["id"], session)


@websocket_api.websocket_command({
    vol.Required("type"): "anyprinthub/spools",
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("action"): vol.In(rolls.ACTIONS),
    vol.Optional("revision"): vol.Match(r"^[0-9a-f]{64}$"),
    vol.Optional("roll"): vol.Match(r"^[0-9a-f]{10}$"),
    vol.Optional("slot"): vol.All(int, vol.Range(min=1, max=16)),
    vol.Optional("name"): vol.All(str, vol.Length(min=1, max=48)),
    vol.Optional("manufacturer"): vol.All(str, vol.Length(max=48)),
    vol.Optional("product"): vol.All(str, vol.Length(max=48)),
    vol.Optional("code"): vol.All(str, vol.Length(max=32)),
    vol.Optional("material"): vol.All(str, vol.Length(min=1, max=48)),
    vol.Optional("color"): vol.All([int], vol.Length(min=3, max=3)),
    vol.Optional("diameter"): vol.Any(int, float),
    vol.Optional("tare"): vol.Any(int, float, None),
    vol.Optional("capacity"): vol.Any(int, float),
    vol.Optional("remaining"): vol.Any(int, float),
    vol.Optional("threshold"): vol.Any(int, float),
    vol.Optional("price"): vol.Any(int, float, None),
    vol.Optional("grams"): vol.Any(int, float),
    vol.Optional("weighed"): bool,
    vol.Optional("confirmed"): bool,
})
@websocket_api.async_response
async def websocket_spools(hass, connection, msg):
    """Only update HA's local inventory. Never send a device or account order."""
    if not connection.user.is_admin:
        connection.send_error(msg["id"], "unauthorized", "Administrator required")
        return
    target = _control_target(hass, connection, msg, reading=msg["action"] == "list")
    if not target:
        return
    _, runtime, pid, authorize = target
    try:
        if "slot" in msg and type(msg["slot"]) is not int:
            raise ValueError
        result = await runtime.rolls.refresh(pid, msg)
        if not authorize() or not connection.user.is_admin:
            raise ValueError
    except (OSError, sqlite3.Error, KeyError, ValueError):
        connection.send_error(msg["id"], "unavailable", "Spool data changed or unavailable")
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({
    vol.Required("type"): "anyprinthub/files",
    vol.Required("entity_id"): cv.entity_id,
    vol.Optional("plate"): vol.All(int, vol.Range(min=1, max=32)),
    vol.Optional("preview_job"): vol.All(str, vol.Length(min=1, max=48)),
    vol.Required("action"): vol.In(("object", "cloud", "more", "directory", "verify", "preview", "detail", "review", "start",
                                    "begin", "inspect", "save", "progress", "abort", "delete_review", "delete")),
    vol.Optional("name"): vol.All(str, vol.Length(min=1, max=255)),
    vol.Optional("size"): int,
    vol.Optional("source"): vol.In(("local", "usb")),
    vol.Optional("key"): vol.All(str, vol.Length(max=48)),
    vol.Optional("small"): bool,
    vol.Optional("slots"): vol.All([int], vol.Length(max=16)),
    vol.Optional("variants"): bool,
    vol.Optional("options"): {str: bool},
    vol.Optional("confirmed"): bool,
})
@websocket_api.async_response
async def websocket_files(hass, connection, msg):
    # The account library may contain files belonging to other printers.
    if not connection.user.is_admin:
        connection.send_error(msg["id"], "unauthorized", "Administrator required")
        return
    target = _control_target(hass, connection, msg, reading=msg["action"] not in ("directory", "verify", "start", "save", "delete"))
    if not target:
        return
    _, runtime, pid, authorize = target
    try:
        result = await runtime.files.request((connection.user.id, id(connection)), pid, msg, authorize)
        if not authorize() or not connection.user.is_admin:
            raise ValueError
    except (CloudError, KeyError, ValueError, OSError, TimeoutError, HomeAssistantError) as error:
        code = error.reason if isinstance(error, CloudError) and error.reason in {"no_space", "indexing"} else "unconfirmed"
        connection.send_error(msg["id"], code, "File action unavailable or unconfirmed")
        return
    if msg["action"] == "review" and result["estimate"]["shortage"]:
        # Keep names, cloud identifiers, local spool IDs and prices out of the event bus.
        shortages = [{"slot": row["slot"], "missing_g": -row["after"]} for row in result["estimate"]["rows"]
                     if row["after"] is not None and row["after"] < 0]
        runtime.notice(pid, "material_shortage")
        runtime._notify()
        hass.bus.async_fire("anyprinthub_material_shortage", {"entity_id": msg["entity_id"], "slots": shortages})
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({
    vol.Required("type"): "anyprinthub/hardware",
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("revision"): str,
    vol.Required("action"): vol.In(hardware.ACTIONS),
    vol.Required("value"): vol.Any(str, bool, int),
    vol.Required("confirmed"): bool,
})
@websocket_api.async_response
async def websocket_hardware(hass, connection, msg):
    target = _control_target(hass, connection, msg)
    if not target:
        return
    _, runtime, pid, authorize = target
    try:
        await runtime.adjust(pid, msg["action"], msg["value"], msg["revision"], authorize)
    except HomeAssistantError:
        connection.send_error(msg["id"], "unconfirmed", "Hardware action unavailable or unconfirmed")
        return
    connection.send_result(msg["id"])


@websocket_api.websocket_command({
    vol.Required("type"): "anyprinthub/ace",
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("revision"): str,
    vol.Required("action"): vol.In((*ace.ORDERS, "preset")),
    vol.Required("box"): int,
    vol.Required("args"): dict,
    vol.Required("confirmed"): bool,
})
@websocket_api.async_response
async def websocket_ace(hass, connection, msg):
    """Only control the status entity's printer. Recheck access after the refresh."""
    target = _control_target(hass, connection, msg)
    if not target:
        return
    entry, runtime, pid, authorized = target
    action, box, args, revision = (msg[k] for k in ("action", "box", "args", "revision"))
    if not ace.integer(box, 0, 1):
        connection.send_error(msg["id"], "not_found", "ACE unavailable")
        return
    if action == "preset":
        view = runtime.ace_view(pid)
        number = args.get("number")
        setting = args.get("setting")
        if (not connection.user.is_admin or view.get("revision") != revision
                or str(box) not in view.get("boxes", {}) or args.keys() != {"number", "setting"}
                or not ace.integer(number, 1, 4) or not ace.valid("dry", box, setting)):
            connection.send_error(msg["id"], "invalid_preset", "Cannot save preset")
            return
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, f"ace_preset_{number}": setting}
        )
        runtime._notify()
    else:
        try:
            await runtime.control_ace(pid, box, action, args, revision, authorized)
        except HomeAssistantError:
            connection.send_error(msg["id"], "unconfirmed", "ACE action unavailable or unconfirmed")
            return
    connection.send_result(msg["id"])


@websocket_api.websocket_command({
    vol.Required("type"): "anyprinthub/history",
    vol.Required("entity_id"): cv.entity_id,
    vol.Optional("statistics", default=False): bool,
    vol.Optional("page", default=1): vol.All(int, vol.Range(min=1, max=1000000)),
})
@websocket_api.async_response
async def websocket_history(hass, connection, msg):
    """Bind the request to an accessible, loaded V2 status entity."""
    entity_id = msg["entity_id"]
    registry = er.async_get(hass)
    row = registry.async_get(entity_id)
    entry = hass.config_entries.async_get_entry(row.config_entry_id) if row and row.config_entry_id else None
    runtime = getattr(entry, "runtime_data", None)
    if (type(msg["page"]) is not int or not runtime or entry.domain != DOMAIN or row.platform != DOMAIN or row.domain != "sensor"
            or not hass.states.get(entity_id)
            or not connection.user.permissions.check_entity(entity_id, POLICY_READ)):
        connection.send_error(msg["id"], "not_found", "Printer unavailable")
        return
    pid = next((p for p in entry.data["printers"]
                if row.unique_id == f"{entry.entry_id}_{p}_printer_status"), None)
    if pid is None:
        connection.send_error(msg["id"], "not_found", "Printer unavailable")
        return
    try:
        if msg["statistics"]:
            data = await runtime.history.statistics(pid)
            if connection.user.is_admin and not runtime.rolls.error:
                data["account"] = runtime.rolls.totals
        else:
            data = await runtime.history.read(pid, msg["page"])
    except CloudError:
        connection.send_error(msg["id"], "unavailable", "History unavailable")
        return
    if (runtime._closed or registry.async_get(entity_id) is not row
            or not connection.user.permissions.check_entity(entity_id, POLICY_READ)):
        connection.send_error(msg["id"], "not_found", "Printer unavailable")
        return
    connection.send_result(msg["id"], data)


@websocket_api.websocket_command({
    vol.Required("type"): "anyprinthub/preferences",
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("group"): vol.In(("assist", "ai", "flush", "queue", "slot")),
    vol.Optional("box"): int,
    vol.Optional("slot"): int,
    vol.Optional("profile"): dict,
    vol.Required("action"): vol.In(("read", "apply")),
    vol.Optional("revision"): vol.Match(r"^[0-9a-f]{32}$"),
    vol.Optional("field"): vol.All(str, vol.Length(min=1, max=20)),
    vol.Optional("value"): vol.Any(bool, int),
    vol.Optional("confirmed"): bool,
})
@websocket_api.async_response
async def websocket_preferences(hass, connection, msg):
    if not connection.user.is_admin:
        connection.send_error(msg["id"], "unauthorized", "Administrator required")
        return
    target = _control_target(hass, connection, msg, reading=msg["action"] == "read")
    if not target:
        return
    _, rt, pid, authorized = target
    try:
        result = await rt.preferences.request(pid, lambda: connection.user.is_admin and authorized(), msg)
    except (ValueError, KeyError, TimeoutError, CloudError, HomeAssistantError):
        connection.send_error(msg["id"], "unconfirmed", "Status unavailable or changed")
        return
    finally:
        rt._notify()
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({
    vol.Required("type"): "anyprinthub/assistant",
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("action"): vol.In(("inspect", "skip", "diagnostics", "record", "stop_record", "check_install",
                                      "firmware_review", "firmware_install", "firmware_arm", "health", "refresh_material")),
    vol.Optional("revision"): vol.Match(r"^[0-9a-f]{32}$"),
    vol.Optional("unit"): vol.In(("printer", "ace0", "ace1")),
    vol.Optional("indices"): vol.All([int], vol.Length(min=1, max=127)),
    vol.Optional("confirmed"): bool,
})
@websocket_api.async_response
async def websocket_assistant(hass, connection, msg):
    """Object names and diagnostic exports are only returned to the requesting admin."""
    action = msg["action"]
    if not connection.user.is_admin:
        connection.send_error(msg["id"], "unauthorized", "Administrator required")
        return
    target = _control_target(hass, connection, msg, reading=action not in ("skip", "firmware_install", "firmware_arm"))
    if not target:
        return
    _, rt, pid, authorized = target
    try:
        if action == "diagnostics":
            result = rt.export_status(pid)
        elif action == "record":
            result = rt.start_recording(pid)
        elif action == "stop_record":
            result = rt.stop_recording(pid)
        elif action == "check_install":
            ok = await rt.history._db(maintenance.database_check)
            if not authorized() or not connection.user.is_admin:
                raise ValueError
            result = dict(database=ok, subscribed=rt.printer_traffic(pid)["mqtt_subscribed"],
                          cloud=rt.cloud_status, known=bool(rt.profile(pid).model.label),
                          limited=rt.profile(pid).model.observation_only or rt.profile(pid).model.conflict)
        elif action == "health":
            result = await rt.health.summary()
        elif action == "firmware_arm":
            from .update import TARGETS
            key = next(k for k, unit in TARGETS.items() if unit == msg["unit"])
            entity = er.async_get(hass).async_get_entity_id("update", DOMAIN, f"{rt.entry.entry_id}_{pid}_{key}")
            if not entity or not hass.states.get(entity):
                raise ValueError
            rt.firmware.arm(pid, msg["unit"], msg["revision"], connection.user.id, authorized)
            result = {"entity_id": entity}
        elif action in ("firmware_review", "firmware_install"):
            install = action == "firmware_install"
            if install != ("revision" in msg) or install != (msg.get("confirmed") is True):
                raise ValueError
            result = await rt.firmware.request(pid, msg["unit"], connection.user.id,
                                               lambda: connection.user.is_admin and authorized(),
                                               msg.get("revision"))
        elif action == "refresh_material":
            await rt.refresh_material(pid)
            result = {"requested": True}
        else:
            if ((action == "skip") != ("revision" in msg) or (action == "skip") != ("indices" in msg)):
                raise ValueError
            result = await rt.parts.request(pid, lambda: connection.user.is_admin and authorized(),
                                            msg.get("revision") if action == "skip" else None, msg.get("indices"))
    except (ValueError, KeyError, TimeoutError, CloudError, HomeAssistantError):
        connection.send_error(msg["id"], "unconfirmed", "Status unavailable or changed")
        return
    finally:
        if action in ("skip", "firmware_install"):
            rt._notify()
    connection.send_result(msg["id"], result)
