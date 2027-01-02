"""Admin and trusted automation actions using the same file checks as the card."""

import re
import shutil
import tempfile

import voluptuous as vol

from homeassistant.components.file_upload import process_uploaded_file
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers.selector import FileSelector

from . import DOMAIN, files, gcode
from .cloud import CloudError
from .file_manager import Browser
from .transfer import CHUNK, Transfer

SAVE = "print_and_upload_save_in_cloud"
ACTIONS = {
    "request_file_list_local": ("list", "local"),
    "request_file_list_udisk": ("list", "usb"),
    "print_file_local": ("print", "local"),
    "print_file_udisk": ("print", "usb"),
    SAVE: ("print", "upload"),
    "print_and_upload_no_cloud_save": ("print", "upload"),
    "delete_file_local": ("delete", "local"),
    "delete_file_udisk": ("delete", "usb"),
    "delete_file_cloud": ("delete", "cloud"),
}
OPTIONS = (*files.OPTIONS, "flow_calibration")


def schema(name, device):
    action, source = ACTIONS[name]
    fields = device.copy()
    if source == "upload":
        fields[vol.Required("uploaded_gcode_file")] = FileSelector({"accept": ".gcode,.gcode.gz"})
    elif source == "cloud":
        fields[vol.Required("file_id")] = vol.Any(int, float, str)
    else:
        fields[vol.Optional("path", default="/")] = str
    if action != "list":
        fields[vol.Optional("confirmed", default=False)] = bool
        if source != "upload":
            fields[vol.Required("filename")] = str
    if action == "print":
        fields[vol.Optional("slot_number", default=list)] = vol.Any(str, int, vol.All([int], vol.Length(max=16)))
        fields.update({vol.Optional(k): bool for k in OPTIONS})
    return vol.Schema(fields)


def invalid(key):
    return ServiceValidationError(translation_domain=DOMAIN, translation_key=key)


def slot_order(value):
    """The editor uses comma-separated slot numbers. YAML may also supply a list."""
    if type(value) is int:
        return [value]
    if isinstance(value, list):
        return value
    if not isinstance(value, str) or len(value) > 128:
        raise invalid("file_settings")
    if not value.strip():
        return []
    parts = [part.strip() for part in value.split(",")]
    if len(parts) > 16 or not all(re.fullmatch(r"[1-9][0-9]?", part) for part in parts):
        raise invalid("file_settings")
    return [int(part) for part in parts]


def take_upload(hass, upload_id):
    """Consume only a one-use HA upload, with bounded memory and no caller-supplied path."""
    fp = tempfile.TemporaryFile()
    try:
        with process_uploaded_file(hass, upload_id) as path:
            name = path.name
            size = path.stat().st_size
            if (not files.valid_name(name) or not name.lower().endswith(gcode.SUFFIXES)
                    or not 0 < size <= gcode.MAX_BYTES):
                raise ValueError
            with path.open("rb") as source:
                shutil.copyfileobj(source, fp, CHUNK)
            if fp.tell() != size:
                raise ValueError
        return name, size, fp
    except BaseException:
        fp.close()
        raise


async def stage(manager, identity, data, valid):
    rt = manager.rt
    if manager.transfer and manager.transfer.phase != "closed":
        raise invalid("file_busy")
    name, size, fp = await rt.hass.async_add_executor_job(take_upload, rt.hass, data["uploaded_gcode_file"])
    try:
        if not valid() or (manager.transfer and manager.transfer.phase != "closed"):
            raise invalid("file_busy")
        tx = Transfer(rt, identity, valid, name, size)
        manager.transfer = tx
        tx.fp, tx.received = fp, size
    except BaseException:
        await rt.hass.async_add_executor_job(fp.close)
        raise
    await manager.transfer_action(identity, {"action": "inspect", "key": tx.key}, valid)
    return tx.key


async def cloud_file(manager, pid, browser, data, valid):
    raw = data["file_id"]
    if isinstance(raw, str) and raw.isascii() and raw.isdecimal() and len(raw) <= 16:
        raw = int(raw)
    if type(raw) is float and raw.is_integer():
        raw = int(raw)
    if not files.identifier(raw):
        raise invalid("file_target")
    while browser.more:
        if not valid():
            raise invalid("file_busy")
        await manager.page(pid, browser)
        for key, item in browser.items.items():
            if item["_id"] == raw:
                if item["name"] != data["filename"]:
                    raise invalid("file_target")
                return key
    raise invalid("file_target")


async def execute(call, rt, pid, authorized):
    manager = rt.files
    action, source = ACTIONS[call.service]
    data = call.data
    if action != "list" and data["confirmed"] is not True:
        raise invalid("file_confirm")
    if "filename" in data and not files.valid_name(data["filename"]):
        raise invalid("file_target")
    if pid in manager.active_actions or rt._lock.locked() or not manager.ready(pid, action == "list"):
        raise invalid("file_busy")
    owner = call.context.user_id, object()
    identity = owner, pid
    route = dict(rt._routes[pid])
    model = rt.profile(pid).model

    def valid():
        return (authorized() and rt._routes.get(pid) == route and rt.profile(pid).model == model
                and rt.cloud_status == "connected" and rt.api.token == rt.entry.data.get("token"))

    async def request(operation, **params):
        if not valid():
            raise invalid("file_busy")
        return await manager.request(owner, pid, {"action": operation, **params}, valid)

    manager.active_actions.add(pid)
    try:
        if not valid():
            raise invalid("file_busy")
        if action == "print":
            slots = slot_order(data["slot_number"])
            view = files.preparation(rt.profile(pid), rt.current(pid), {"paints": []})
            options = {k: data[k] for k in OPTIONS if k in data and (data[k] or k in view["options"])}
            available = {s["slot"] for s in view["slots"]}
            if (view["reason"] or bool(slots) != view["mapped"] or not options.keys() <= set(view["options"])
                    or any(type(n) is not int or n not in available for n in slots)):
                raise invalid("file_settings")

        if source == "upload":
            key = await stage(manager, identity, data, valid)
            browser = manager.browsers[identity]
            browser.retain_upload = call.service == SAVE
        else:
            browser = Browser(source, route, data.get("path", "/"), strict=action != "list")
            manager.browsers[identity] = browser
            if source == "cloud":
                key = await cloud_file(manager, pid, browser, data, valid)
            else:
                try:
                    files.directory_order(pid, source, browser.path)
                except ValueError:
                    raise invalid("file_target") from None
                await manager.directory(pid, browser, valid)
                if browser.read_only and action != "list":
                    await request("verify", confirmed=True)
                    browser = manager.browsers[identity]
                if not valid():
                    raise invalid("file_busy")
                if action == "list":
                    if not call.return_response:
                        return None
                    items = [{k: item.get(k) for k in ("name", "folder", "size", "date")}
                             for item in browser.items.values()]
                    return {"source": source, "path": browser.path, "items": items, "count": len(items),
                            **({"read_only": True} if browser.read_only else {})}
                matches = [k for k, item in browser.items.items()
                           if not item["folder"] and item["name"] == data["filename"]]
                if len(matches) != 1:
                    raise invalid("file_target")
                key = matches[0]
        if action == "delete":
            review = await request("delete_review", key=key)
            await request("delete", key=review["ticket"], confirmed=True)
            result = {"status": "deleted", "source": source}
        else:
            detail = await request("detail", key=key)
            if detail["reason"]:
                raise invalid("file_settings")
            review = await request("review", key=key, slots=slots, options=options)
            if not review["ticket"]:
                raise invalid("file_shortage")
            await request("start", key=review["ticket"], confirmed=True)
            result = {"status": "accepted", "source": source}
            if source == "upload":
                result["saved_in_cloud"] = browser.retain_upload
        return result if call.return_response else None
    except (ServiceValidationError, Unauthorized):
        raise
    except CloudError as error:
        key = {"no_space": "file_space", "indexing": "file_indexing"}.get(error.reason, "file_unconfirmed")
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key=key) from None
    except (OSError, ValueError, KeyError, HomeAssistantError, RecursionError):
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="file_unconfirmed") from None
    finally:
        manager.browsers.pop(identity, None)
        manager.active_actions.discard(pid)
        if (tx := manager.transfer) and tx.owner == identity:
            await tx.close()
