"""Translate only recognised Cloud and MQTT fields into the same readings."""

import re
from math import isfinite

from .snapshot import Reading

PLATES = {1: "textured_pei_plate", 2: "smooth_transfer_plate", 3: "low_temperature_plate"}
MATERIALS = {1: "brass", 2: "hardened_steel"}
PRINT_STATES = {1: "printing", 2: "finished", 3: "cancelled", 4: "downloading",
                5: "checking", 6: "preheating", 7: "slicing", 9: "leveling"}
PREPARATION = {
    "nozzle_purging", "nozzle_heating", "nozzle_cooling", "nozzle_cooling_off", "nozzle_wiping",
    "hotbed_heating", "hotbed_cooling_off", "auto_leveling", "z_offset_calibrating",
    "frequency_sweeping", "filament_cutting", "extfilbox_filament_feeding",
    "extfilbox_filament_unfeeding", "ace_filament_feeding", "ace_filament_unfeeding",
}
TERMINAL = {"finished", "failed", "cancelled"}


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
    for key in ("curr_hotbed_temp", "curr_nozzle_temp", "target_hotbed_temp", "target_nozzle_temp"):
        add(key, _mapping(row.get("parameter")).get(key, row.get(key)), "°C")
    for key in ("fan_speed_pct", "aux_fan_speed_pct", "print_speed_pct"):
        add(key, row.get(key), "%")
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
        if model == "20030":
            boxes = [box for box in boxes if _number(_mapping(box).get("id")) != -1]
        for index, box in enumerate(boxes[:2]):
            box = _mapping(box)
            add("secondary_ace_current_temperature" if index else "ace_current_temperature", box.get("temp"), "°C")
            if str(box.get("model_id")) == "40002":
                add("secondary_ace_humidity" if index else "ace_humidity", box.get("humidity"), "%")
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


def job_readings(data: dict, model: str, state=None, *, busy=False) -> dict[str, Reading]:
    values = {}
    progress = _number(data.get("progress"))
    if progress is not None and 0 <= progress <= 100:
        values["job_progress"] = Reading(str(progress), "%")
    for source, target in (("print_time", "job_time_elapsed"), ("remain_time", "job_time_remaining"),
                           ("curr_layer", "job_current_layer"), ("total_layers", "job_total_layers")):
        if (value := _number(data.get(source))) is None or value < 0:
            continue
        if source == "print_time" and model == "20029":
            value /= 60
        values[target] = Reading(str(value), "min" if source.endswith("time") else None)
    if state is None:
        code = _number(data.get("print_status"))
        state = PRINT_STATES.get(code)
        if model == "20030" and busy:
            if code in (19, 27, 29, 30) and progress == 0:
                state = "preheating"
            elif code in (19, 26) and progress is not None and 0 < progress < 100:
                state = "printing"
    if state == "printing" and _number(data.get("pause")) == 1:
        state = "paused"
    if state in (*PRINT_STATES.values(), "paused", "failed"):
        values["job_state"] = Reading(state)
    return values


def report(payload: dict, model: str) -> dict[str, Reading]:
    if payload.get("code", 200) not in (200, 1):
        return {}
    action, state = payload.get("action"), payload.get("state")
    # A busy device need not have an active print job.
    if payload.get("type") == "status" and action == "workReport" and state in ("free", "busy"):
        return {"work_state": Reading(state)}
    if action == "onlineReport" and state in ("online", "offline"):
        return {"printer_online": Reading("on" if state == "online" else "off")}
    data = _mapping(payload.get("data"))
    values = readings(data, model)
    if payload.get("type") == "print":
        if isinstance(state, str) and state in PREPARATION:
            state = "preheating"
        elif state in ("stoped", "stopped", "canceled"):
            state = "cancelled"
        elif state == "updated" and (_number(data.get("progress")) or 0) > 0:
            state = "printing"
        values.update(job_readings(data, model, state))
    return values
