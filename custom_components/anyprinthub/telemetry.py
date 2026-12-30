"""Translate only recognised Cloud and MQTT fields into the same readings."""

import re
from math import isfinite

from .snapshot import Reading

PLATES = {1: "textured_pei_plate", 2: "smooth_transfer_plate", 3: "low_temperature_plate"}
MATERIALS = {1: "brass", 2: "hardened_steel"}


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _number(value):
    if type(value) not in (int, float, str):
        return None
    try:
        n = float(value)
        return n if isfinite(n) else None
    except (ValueError, OverflowError):
        return None


def _seconds(value):
    if isinstance(value, str) and (match := re.fullmatch(r"(\d{1,8})hour(\d{1,2})min", value.strip())):
        return int(match[1]) * 3600 + int(match[2]) * 60
    minutes = _number(value)
    return int(minutes * 60) if minutes is not None and 0 <= minutes < 10**10 else None


def readings(row: dict, model: str) -> dict[str, Reading]:
    result = {}

    def add(key, raw, unit=None):
        if (value := _number(raw)) is not None:
            result[key] = Reading(str(value), unit)

    online = _number(row.get("device_status"))
    if online in (1, 2):
        result["printer_online"] = Reading("on" if online == 1 else "off")
    for key in ("curr_hotbed_temp", "curr_nozzle_temp"):
        add(key, _mapping(row.get("parameter")).get(key, row.get(key)), "°C")
    base = _mapping(row.get("base"))
    add("print_count", row.get("print_count"))
    add("total_print_time", _seconds(base.get("print_totaltime", row.get("print_totaltime"))), "s")
    mass = base.get("material_used", row.get("material_used"))
    if isinstance(mass, str) and (match := re.fullmatch(r"(\d+(?:\.\d+)?)\s*(kg|g)", mass.strip().lower())):
        add("total_material_used", float(match[1]) / (1000 if match[2] == "g" else 1), "kg")
    boxes = row.get("multi_color_box")
    if isinstance(boxes, dict):
        boxes = [boxes]
    if isinstance(boxes, list):
        for index, box in enumerate(boxes[:2]):
            box = _mapping(box)
            add("secondary_ace_current_temperature" if index else "ace_current_temperature", box.get("temp"), "°C")
            if index == 0 and str(box.get("model_id")) == "40002":
                add("ace_humidity", box.get("humidity"), "%")
    if model == "20030":
        hardware = _mapping(row.get("hardware_settings"))
        plate = _mapping(row.get("hotbed_settings"))
        if p := PLATES.get(_number(plate.get("material"))):
            result["build_plate_type"] = Reading(p)
        if m := MATERIALS.get(_number(hardware.get("material"))):
            result["nozzle_material"] = Reading(m)
        if (_number(hardware.get("diameter")) or 0) > 0:
            add("nozzle_diameter", hardware["diameter"], "mm")
    return result


def report(payload: dict, model: str) -> dict[str, Reading]:
    if payload.get("code", 200) not in (200, 1):
        return {}
    action, state = payload.get("action"), payload.get("state")
    if action == "onlineReport" and state in ("online", "offline"):
        return {"printer_online": Reading("on" if state == "online" else "off")}
    data = _mapping(payload.get("data"))
    values = readings(data, model)
    if payload.get("type") == "print":
        if state in ("printing", "leveling", "paused", "finished", "failed", "preheating"):
            values["job_state"] = Reading(state)
        if (progress := _number(data.get("progress"))) is not None and 0 <= progress <= 100:
            values["job_progress"] = Reading(str(progress), "%")
    return values
