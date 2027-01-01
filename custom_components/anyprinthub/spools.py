"""Passive material inventory. Only normalized fields cross the MQTT boundary."""

import hashlib
import re
from dataclasses import dataclass, field

from .models import ACE_2_PRO, KOBRA_X

RACK = "material_rack_spools"
PRIMARY = "ace_spools"
SECONDARY = "secondary_ace_spools"
SOURCES = (RACK, PRIMARY, SECONDARY)
PREFIX = "spool:"


@dataclass(frozen=True, slots=True)
class Slot:
    status: int | None
    material: str | None
    color: tuple[int, int, int] | None
    percent: float | None
    editable: bool = False
    tag: str | None = field(default=None, repr=False)


SpoolValue = Slot | int | bool | str | tuple[int, ...] | None


def _integer(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"-?\d{1,8}", value):
        return int(value)
    return None


def _material(value):
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 +._/-]{0,31}", value.strip()):
        return value.strip()
    return None


def _rgb(value):
    if isinstance(value, list) and len(value) == 3 and all(type(v) is int and 0 <= v <= 255 for v in value):
        return tuple(value)
    return None


def _indexed(items, key, allowed):
    """Do not resolve conflicting IDs by array order."""
    found = {}
    for entry in items:
        if isinstance(entry, dict) and (index := _integer(entry.get(key))) in allowed:
            found[index] = entry if index not in found else None
    return {i: item for i, item in found.items() if item is not None}


def _tag(raw):
    """A SKU or a slot index identifies neither a physical roll nor its remaining mass."""
    for key in ("spool_uid", "rfid_uid", "tag_uid"):
        value = raw.get(key)
        if isinstance(value, str):
            uid = value.strip().replace(":", "").replace("-", "").lower()
            if re.fullmatch(r"[a-f0-9]{8,64}", uid) and len(set(uid)) > 1:
                return hashlib.sha256(uid.encode()).hexdigest()
    return None


def _slot(raw):
    status = _integer(raw.get("status"))
    value = raw.get("consumables_percent")
    recognized = status == 5 and _integer(raw.get("edit_status")) == 0
    percent = value if recognized and type(value) in (int, float) and 0 <= value <= 100 else None
    return Slot(status, _material(raw.get("type")), _rgb(raw.get("color")), percent,
                status == 5 and _integer(raw.get("edit_status")) == 1, _tag(raw) if status == 5 else None)


def _external(data, *, partial):
    if not isinstance(data, dict):
        return {}
    result = {}
    if not partial:
        holder = _integer(data.get("id"))
        if holder is None or holder < 0:
            return {}
        result["spool:external:present"] = True
    for field, parse in (("loaded", _integer), ("current_status", _integer), ("type", _material), ("color", _rgb)):
        if field in data:
            result[f"spool:external:{field}"] = parse(data[field])
    return result


def _boxes(raw, model, *, partial):
    boxes = [raw] if isinstance(raw, dict) else raw
    if not isinstance(boxes, list):
        return {}
    is_x = model == KOBRA_X
    indexed = _indexed(boxes, "id", (-1, 0, 1) if is_x else (0, 1))
    result = {}
    if not partial and (not boxes or any("slots" in box or "loaded_slot" in box for box in indexed.values())):
        # Duplicate IDs cannot supply a trusted slot, but an attached ACE
        # still reserves the rack inlet even if its own data is ambiguous.
        ids = {_integer(box.get("id")) for box in boxes if isinstance(box, dict)}
        result["spool:layout"] = tuple(sorted(indexed.keys() | (ids & {0, 1})))
        result["spool:single"] = isinstance(raw, dict)
    for box_id, box in indexed.items():
        prefix = f"spool:{box_id}:"
        if box_id >= 0:
            for field in ("auto_feed", "status"):
                if field in box:
                    flag = _integer(box[field])
                    result[prefix + field] = bool(flag) if flag in (0, 1) else None
        slots = box.get("slots")
        if isinstance(slots, list):
            for index, slot in _indexed(slots, "index", range(4)).items():
                if "status" in slot:
                    result[prefix + str(index)] = _slot(slot)
        if "model_id" in box and (isinstance(slots, list) or "loaded_slot" in box):
            result[prefix + "pro"] = _integer(box["model_id"]) == int(ACE_2_PRO)
        loaded = _integer(box.get("loaded_slot"))
        if loaded in range(-1, 4):
            result[prefix + "loaded"] = loaded
    if result:
        result["spool:x"] = is_x
    return result


def cloud_spools(row, model):
    result = _boxes(row.get("multi_color_box"), model, partial=False)
    if model != KOBRA_X:
        result.update(_external(row.get("external_shelves"), partial=False))
        if "external_shelves" in row and "spool:external:present" not in result:
            result["spool:external:present"] = False
    return result


def mqtt_spools(kind, action, state, data, model):
    if kind == "extfilbox" and action == "reportInfo" and state == "success" and model != KOBRA_X:
        return _external(data, partial=True)
    if kind != "multiColorBox":
        return {}
    if state == "success" and action in ("getInfo", "setInfo", "refresh"):
        return _boxes(data.get("multi_color_box"), model, partial=True)
    if state == "done" and action == "setAutoFeed":
        change = _boxes(data.get("multi_color_box"), model, partial=True)
        return {key: flag for key, flag in change.items() if key.endswith(":auto_feed") and flag is not None}
    if state == "done" and action in ("autoUpdateInfo", "feedFilament"):
        raw = data if action == "autoUpdateInfo" else data.get("multi_color_box")
        return _boxes(raw, model, partial=True)
    return {}


def superseded(key, values):
    """A fresh cloud inventory can remove an entire source before the MQTT TTL."""
    source = key.split(":")[1]
    if source == "external":
        return not values.get("spool:external:present")
    layout = values.get("spool:layout")
    return layout is not None and source in ("-1", "0", "1") and int(source) not in layout


def merge_cloud(values, detail, *, cached=False):
    """Keep the other sources when /info reports only one box as an object."""
    layout = detail.get("spool:layout")
    if layout is not None and detail.get("spool:single") and not cached and "spool:layout" in values:
        # A Kobra X can return [-1, 0] in the printer list but only {-1} in
        # the detail response. Combine only readings from this same poll.
        detail = dict(detail)
        detail["spool:layout"] = tuple(sorted(set(values["spool:layout"]).union(layout)))
        detail["spool:single"] = False
        values.update(detail)
        return
    for key in list(values):
        if not key.startswith(PREFIX):
            continue
        external = key.startswith("spool:external:")
        if ("spool:external:present" if external else "spool:layout") in detail:
            del values[key]
    values.update(detail)


def _group(values, box, start, reserved):
    prefix = f"spool:{box}:"
    loaded = values.get(prefix + "loaded")
    pro = box >= 0 and values.get(prefix + "pro") is True
    source = "internal" if box == -1 else "ace"
    slots = []
    for index in range(4):
        item = values.get(prefix + str(index))
        feed = reserved and index == 3
        status = item.status if isinstance(item, Slot) and not feed else None
        occupied = status == 5 if status in (4, 5) else None
        number = None if feed else start + index
        # A standalone X addresses its rack locally. With ACE the rack has
        # negative mapping indices, and its fourth bay becomes the ACE inlet.
        mapping = index if box == -1 and not reserved else box * 4 + index
        slots.append({
            "box_id": box, "source": source, "local_slot": index + 1,
            "ams_index": mapping if occupied else None,
            "slot": number, "display_slot": number, "reserved_by_ace": feed,
            "status": status, "spool_loaded": occupied,
            "editable": box >= 0 and occupied is True and item.editable,
            "fed": occupied is True and loaded == index,
            "material_type": item.material if occupied else None,
            "color": list(item.color) if occupied and item.color else None,
            "consumables_percent": item.percent if occupied and pro else None,
        })
    group = {"source": source, "box_id": box, "loaded_slot": loaded, "spool_info": slots}
    if box >= 0:
        group.update(auto_feed=values.get(prefix + "auto_feed"), connected=values.get(prefix + "status"))
    return group


def inventory(values):
    """Return one-based display numbers, preserving the raw zero-based loaded slot."""
    boxes = set(values.get("spool:layout", ()))
    for box in (-1, 0, 1):
        if any(f"spool:{box}:{i}" in values for i in range(4)):
            boxes.add(box)
    is_x = values.get("spool:x") is True
    has_ace = bool(boxes & {0, 1})
    result = {}
    if is_x and -1 in boxes:
        result[RACK] = _group(values, -1, 1, has_ace)
    elif not is_x and not has_ace and values.get("spool:external:present"):
        occupied = values.get("spool:external:loaded") == 1
        color = values.get("spool:external:color")
        result[RACK] = {"source": "external", "box_id": -1, "loaded_slot": None, "spool_info": [{
            "source": "external", "box_id": -1, "local_slot": 1, "slot": 1, "display_slot": 1,
            "ams_index": None,
            "reserved_by_ace": False, "fed": False, "spool_loaded": occupied,
            "status": values.get("spool:external:current_status") or 0,
            "material_type": values.get("spool:external:type") if occupied else None,
            "color": list(color) if occupied and color else None, "consumables_percent": None,
        }]}
    for box, key in enumerate((PRIMARY, SECONDARY)):
        if box in boxes:
            result[key] = _group(values, box, (4 if is_x else 1) + box * 4, False)
    return result
