"""File metadata and explicit print orders. Never forward a raw browser or MQTT payload."""

import json
import re

from . import materials, spools
from .models import KOBRA_X, model_number

LIMIT = 20
OPTIONS = {"auto_leveling": 37, "vibration_compensation": 38, "camera_timelapse": 39, "ai_detect": 36}
SOURCES = {"cloud": 0, "local": 1, "usb": 2}
ACTIONS = {"listLocal": "local", "listUdisk": "usb"}


def valid_name(value):
    return (isinstance(value, str) and 0 < len(value) <= 255 and value == value.strip()
            and value not in (".", "..") and not re.search(r"[/\\:\x00-\x1f\x7f\ud800-\udfff\u202a-\u202e\u2066-\u2069]", value))


def number(value):
    return value if type(value) in (float, int) and 0 <= value < 2**53 else None


def identifier(value):
    return value if type(value) is int and 0 < value < 2**53 else None


def mass(row):
    """Return grams only from explicit mass units or complete slicer weights."""
    raw, unit = row.get("supplies_usage"), row.get("supplies_unit") or row.get("supplies_usage_unit")
    if unit in ("g", "kg") and number(raw) is not None:
        return round(raw * (1000 if unit == "kg" else 1), 3)
    return None


def weight(colors):
    if colors and all(c["grams"] is not None for c in colors):
        return round(sum(c["grams"] for c in colors), 3)
    return None


def paints(row):
    params = row.get("slice_param")
    if isinstance(params, str) and params:
        params = json.loads(params)
    if params and not isinstance(params, dict):
        raise ValueError
    entries = (params or {}).get("paint_infos")
    if entries is None:
        entries = row.get("paint_infos") or []
    if not isinstance(entries, list) or len(entries) > 16:
        raise ValueError
    result = {}
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError
        index = item.get("paint_index")
        if type(index) is not int or index in result or not 0 <= index <= 255:
            raise ValueError
        result[index] = dict(index=index, material=spools._material(item.get("material_type")),
                             color=spools._rgb(item.get("paint_color")), grams=number(item.get("filament_used_g", item.get("filament_used")))
                             if item.get("filament_unit", "g") == "g" else None)
    return [result[i] for i in sorted(result)]


def cloud_item(row, page, model):
    if not isinstance(row, dict) or row.get("is_delete", 0) not in (0, "0", False):
        return None
    name = row.get("old_filename") or row.get("filename")
    file_id = identifier(row.get("id"))
    if not valid_name(name) or not file_id:
        return None
    gcode = identifier(row.get("gcode_id"))
    names = row.get("printer_names")
    labels = [x.casefold().strip().removeprefix("anycubic ") for x in names if isinstance(x, str)] if isinstance(names, list) else []
    labels = [re.sub(r"[\s_-]+0[.]\d+(?:\s*mm)?(?:\s+nozzle)?$", "", x) for x in labels]
    machine = model_number(row.get("machine_type"))
    reason = None
    if not gcode or not name.lower().endswith((".gcode", ".gcode.gz", ".gcode.3mf")):
        reason = "format"
    elif ((machine and machine != model.number) or
          (labels and (model.label or "").casefold() not in labels) or not (machine or labels)):
        reason = "model"
    dims = [number(row.get("size_" + x)) for x in "xyz"]
    try:
        colors = paints(row)
    except (ValueError, RecursionError):
        colors, reason = [], "metadata"
    return dict(_requirements=materials.requirements(row),
                name=name, size=number(row.get("size")), date=number(row.get("time")), folder=False,
                seconds=number(row.get("estimate")), grams=mass(row) if mass(row) is not None else weight(colors),
                meters=number(row.get("supplies_usage")) if row.get("supplies_unit") == "m" else None,
                material=spools._material(row.get("material_name")), dimensions=dims if all(dims) else None,
                paints=colors, reason=reason, _url=row.get("thumbnail") if isinstance(row.get("thumbnail"), str) else "",
                _id=file_id, _gcode=gcode, _page=page)


def delete_report(body):
    if (body.get("type") == "file" and body.get("action") in ("deleteLocal", "deleteUdisk")
            and body.get("state") == "success" and str(body.get("code", 200)) == "200"):
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        msgid = body.get("msgid") or data.get("msgid")
        if type(msgid) in (str, int):
            return ("local" if body["action"] == "deleteLocal" else "usb", str(msgid))


def delete_order(pid, source, path, item):
    if item["folder"] or not valid_name(item["name"]):
        raise ValueError
    order = directory_order(pid, source, path)
    order["order_id"] = 104 if source == "local" else 102
    order["data"].update(filename=item["name"], filetype=-1)
    return order


def directory_report(body):
    source = ACTIONS.get(body.get("action")) if isinstance(body.get("action"), str) else None
    data = body.get("data")
    if (not source or body.get("type") != "file" or body.get("state") != "done"
            or str(body.get("code", 200)) != "200" or not isinstance(data, dict)):
        return None
    records = data.get("records", [] if data.get("list_mode") == 0 else None)
    if not isinstance(records, list) or len(records) > 2000:
        return None
    items = {}
    for row in records:
        if not isinstance(row, dict) or not valid_name(name := row.get("filename")):
            continue
        if name in items:
            return None
        if str(row.get("is_dir", 0)) not in ("0", "1", "False", "True"):
            continue
        folder = str(row.get("is_dir", 0)) in ("1", "True")
        printable = name.lower().endswith((".gcode", ".gcode.gz", ".gcode.3mf"))
        items[name] = dict(name=name, folder=folder, size=number(row.get("size")),
                           date=number(row.get("timestamp")), paints=[], reason=None if printable else "format")
    return source, data.get("path"), body.get("msgid", data.get("msgid")), list(items.values())


def directory_order(pid, source, path):
    if (source not in ("local", "usb") or not path.startswith("/") or len(path) > 1024
            or path != "/" and not all(valid_name(x) for x in path[1:].split("/"))):
        raise ValueError
    return dict(printer_id=int(pid), order_id=103 if source == "local" else 101,
                project_id=0, data={"path": path})


def preparation(profile, values, item):
    groups = spools.inventory(values)
    slots = []
    mapped = profile.model.codec == KOBRA_X or bool(profile.boxes)
    for group in groups.values():
        if group["source"] == "external":
            continue
        mapped = True
        for slot in group["spool_info"]:
            if (slot["spool_loaded"] and not slot["reserved_by_ace"] and slot["ams_index"] is not None
                    and slot["material_type"] and slot["color"]):
                slots.append(dict(slot=slot["display_slot"], material=slot["material_type"],
                                  color=slot["color"], source=slot["source"], wire=slot["ams_index"]))
    options = [k for k, flag in OPTIONS.items() if flag in (profile.functions or ())]
    if profile.model.technology == "fdm" and (profile.model.label or "").startswith(("Kobra 3", "Kobra S1", "Kobra X")):
        options.insert(1, "flow_calibration")
    if getattr(values.get("peripheral_camera"), "value", None) == "off":
        options = [k for k in options if k not in ("camera_timelapse", "ai_detect")]
    reason = item.get("reason")
    if not reason and ((mapped and not slots) or (not mapped and len(item["paints"]) > 1)):
        reason = "slots"
    checks = materials.preflight(item, values)
    if not reason and any(c["state"] == "mismatch" for c in checks.values()):
        reason = "hardware"
    for slot in slots:
        slot["matches"] = [materials.match(paint.get("material"), slot["material"]) for paint in item["paints"]]
    return dict(mapped=mapped, slots=slots, options=options, reason=reason, model=profile.model.label, checks=checks)


def start_order(pid, source, path, item, view, chosen, options, *, variants=False):
    if (item["folder"] or view["reason"] or item["reason"] or not valid_name(item["name"])
            or not isinstance(options, dict) or not set(options).issubset(view["options"])
            or any(type(value) is not bool for value in options.values())
            or not isinstance(chosen, list) or len(chosen) > 16 or any(type(s) is not int for s in chosen)
            or bool(chosen) != view["mapped"]):
        raise ValueError
    settings = {"ai_detect": 0, "camera_timelapse": 0, **{k: int(v) for k, v in options.items()}}
    data = dict(filetype=0 if source == "upload" else SOURCES[source], file_key="", file_name="", task_settings=settings)
    if source in ("cloud", "upload"):
        data.update(file_id=item.get("_id") if source == "upload" else item["_id"],
                    hollow_param=None, is_delete_file=int(source == "upload"), matrix="", project_type=1,
                    punching_param=None, slice_param=None, slice_size=None, template_id=0)
    else:
        directory_order(pid, source, path)
        data.update(filename=item["name"], filepath=path)
    colors = item["paints"]
    if chosen and colors and len(colors) != len(chosen):
        raise ValueError
    mapping = []
    for i, number_ in enumerate(chosen):
        slot, = [s for s in view["slots"] if s["slot"] == number_]
        paint = colors[i] if colors else {}
        material = paint.get("material") or slot["material"]
        kind = materials.match(material, slot["material"])
        if kind == "blocked" or (kind == "variant" and variants is not True):
            raise ValueError
        mapping.append(dict(ams_color=slot["color"], ams_index=slot["wire"], material_type=material,
                            paint_index=paint.get("index", i), paint_color=slot["color"],
                            filament_used=paint.get("grams") or 0))
    return dict(printer_id=int(pid), order_id=1, project_id=0, data=data, settings=None,
                ams_info={"ams_box_mapping": mapping, "use_ams": True} if mapping else None)
