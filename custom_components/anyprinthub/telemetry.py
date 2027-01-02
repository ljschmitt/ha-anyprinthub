"""Translate only recognised Cloud and MQTT fields into the same readings."""

import re
from datetime import UTC, datetime, timedelta
from math import isfinite

from . import guide, workbench
from .capabilities import RESIN
from .models import ACE_2_PRO, KOBRA_X, S1_MAX
from .snapshot import Drying, Reading
from .spools import SpoolValue, cloud_spools, mqtt_spools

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
ACTIVE = set(PRINT_STATES.values()) - TERMINAL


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


def _ace_boxes(raw, *, partial):
    """MQTT may report just one changed box. Never infer its ID from position."""
    boxes = [raw] if isinstance(raw, dict) else raw
    if not isinstance(boxes, list):
        return
    if not partial and len(boxes) <= 2 and all("id" not in _mapping(b) for b in boxes):
        # Older cloud snapshots supply only an ordered pair or a single box.
        for index, box in enumerate(boxes):
            yield index, _mapping(box)
        return
    by_id = {}
    for box in boxes:
        key = _mapping(box).get("id")
        if type(key) not in (int, str) or key not in (0, 1, "0", "1"):
            continue
        index = int(key)
        # Duplicate IDs are ambiguous even when the last value looks valid.
        by_id[index] = box if index not in by_id else None
    for index, box in by_id.items():
        if box is not None:
            yield index, box


def _drying(raw, model, action):
    data = _mapping(raw)
    status = _number(data.get("status"))
    if status == 0:
        return Drying(False)
    if status != 1:
        return None
    target = _number(data.get("target_temp"))
    # remain_time is in minutes, even on firmware sending duration in seconds.
    minutes = _number(data.get("remain_time"))
    duration = _number(data.get("duration"))
    raw_duration = int(duration) if duration and duration.is_integer() and 0 < duration <= 43200 else None
    # Stay within the supported 12-hour range. Do not infer units from a large number alone.
    total = raw_duration if raw_duration and raw_duration <= 720 else None
    if total and minutes is not None and minutes > total:
        total = None
    mixed = model == KOBRA_X and action in ("getInfo", "autoUpdateDryStatus")
    return Drying(
        True,
        target if target is not None and target > 0 else None,
        int(minutes) if minutes is not None and minutes.is_integer() and 0 <= minutes < 10**9 else None,
        total, raw_duration if mixed else None, mixed and action == "autoUpdateDryStatus",
    )


def readings(row: dict, model: str, *, partial=False, allow_drying=True, dry_action=None) -> dict[str, Reading | Drying | SpoolValue]:
    result = {} if partial else cloud_spools(row, model)

    def add(key, raw, unit=None):
        if (value := _number(raw)) is not None:
            result[key] = Reading(str(value), unit)

    online = _number(row.get("device_status"))
    if online in (1, 2):
        result["printer_online"] = Reading("on" if online == 1 else "off")
    for key in ("curr_hotbed_temp", "curr_nozzle_temp", "target_hotbed_temp", "target_nozzle_temp"):
        add(key, _mapping(row.get("parameter")).get(key, row.get(key)), "°C")
    result.update(motion(row))
    base = _mapping(row.get("base"))
    add("print_count", row.get("print_count"))
    add("total_print_time", _seconds(base.get("print_totaltime", row.get("print_totaltime"))), "s")
    mass = base.get("material_used", row.get("material_used"))
    if isinstance(mass, str) and (match := re.fullmatch(r"(\d+(?:\.\d+)?)\s*(kg|g)", mass.strip().lower())):
        add("total_material_used", float(match[1]) / (1000 if match[2] == "g" else 1), "kg")
    for index, box in _ace_boxes(row.get("multi_color_box"), partial=partial):
        prefix = "secondary_" if index else ""
        add(prefix + "ace_current_temperature", box.get("temp"), "°C")
        if allow_drying and (dry := _drying(box.get("drying_status"), model, dry_action)) is not None:
            result[prefix + "dry_status"] = dry
        if str(box.get("model_id")) == ACE_2_PRO:
            humidity = _number(box.get("humidity"))
            if humidity is not None and 0 <= humidity <= 100:
                add(prefix + "ace_humidity", humidity, "%")
    if model == KOBRA_X:
        hardware = _mapping(row.get("hardware_settings"))
        plate = _mapping(row.get("hotbed_settings"))
        if p := PLATES.get(_number(plate.get("material"))):
            result["build_plate_type"] = Reading(p)
        if m := MATERIALS.get(_number(hardware.get("material"))):
            result["nozzle_material"] = Reading(m)
        if (_number(hardware.get("diameter")) or 0) > 0:
            add("nozzle_diameter", hardware["diameter"], "mm")
    return result


def motion(data):
    settings = _mapping(data.get("settings"))
    params = _mapping(data.get("parameter"))
    result = {}
    for key in ("fan_speed_pct", "aux_fan_speed_pct", "print_speed_pct", "box_fan_level", "print_speed_mode"):
        value = _number(settings.get(key, data.get(key, params.get(key))))
        if value is None or value < 0:
            continue
        if key in ("box_fan_level", "print_speed_mode"):
            if value.is_integer() and value <= 255:
                result[key] = Reading(str(int(value)))
        elif value <= (1000 if key == "print_speed_pct" else 100):
            result[key] = Reading(str(value), "%")
    return result


def mode_title(mode, options):
    """Use only the description for the reported mode. Codes vary by model."""
    if isinstance(options, list):
        for option in options[:32]:
            item = _mapping(option)
            title = item.get("title")
            if (_number(item.get("print_speed_mode")) == int(mode)
                    and isinstance(title, str) and re.fullmatch(r"[\w .%+()-]{1,32}", title.strip())):
                return title.strip()
    return mode


def job_readings(data: dict, model: str, state=None, *, busy=False) -> dict[str, Reading]:
    values = motion(data)
    settings = _mapping(data.get("settings"))
    for key in ("target_hotbed_temp", "target_nozzle_temp"):
        if (target := _number(settings.get(key, data.get(key)))) is not None:
            values[key] = Reading(str(target), "°C")
    inner = _mapping(settings.get("settings"))
    for key, (source, unit) in RESIN.items():
        value = _number(data.get(source, settings.get(source, inner.get(source))))
        if value is not None and 0 <= value < 10**7:
            if key in ("job_anti_alias_count", "job_bottom_layers") and not value.is_integer():
                continue
            values[key] = Reading(str(value), unit)
    name = data.get("gcode_name") or data.get("display_filename") or data.get("filename")
    if isinstance(name, str) and "://" not in name:
        name = re.split(r"[/\\]", name)[-1].strip()
        if (name and name not in (".", "..") and name.isprintable()
                and not any(c in name for c in "?#<>:")):
            values["job_name"] = Reading(name[:160])
    progress = _number(data.get("progress"))
    if progress is not None and 0 <= progress <= 100:
        values["job_progress"] = Reading(str(progress), "%")
    for source, target in (("print_time", "job_time_elapsed"), ("remain_time", "job_time_remaining"),
                           ("curr_layer", "job_current_layer"), ("total_layers", "job_total_layers")):
        value = _number(data.get(source, settings.get(source)))
        if value is None or not 0 <= value <= 10**7:
            continue
        if source.endswith("layer") and not value.is_integer():
            continue
        if source == "print_time" and model == S1_MAX:
            value /= 60
        values[target] = Reading(str(value), "min" if source.endswith("time") else None)
    if state is None:
        code = _number(data.get("print_status"))
        state = PRINT_STATES.get(code)
        if model == KOBRA_X and busy:
            if code in (19, 27, 29, 30) and progress == 0:
                state = "preheating"
            elif code in (19, 26) and progress is not None and 0 < progress < 100:
                state = "printing"
    if state in ACTIVE and _number(data.get("pause")) == 1:
        state = "paused"
    if state in (*PRINT_STATES.values(), "paused", "failed"):
        values["job_state"] = Reading(state)
        values["job_phase"] = Reading(state)
    if state in ACTIVE and progress != 100:
        forecast(values, data, progress)
    return values


def forecast(values, data, progress):
    """Use one job snapshot only. Never extrapolate during the first few layers."""
    elapsed = _number(getattr(values.get("job_time_elapsed"), "value", None))
    left = _number(getattr(values.get("job_time_remaining"), "value", None))
    total = next((v / 60 for key in ("estimate_seconds", "estimate")
                  if (v := _number(data.get(key))) and 0 < v <= 90 * 86400), None)
    source = "reported"
    if left and total and left > 3 * total:
        # Some projects report seconds in the minutes field. Require a plausible fit.
        left = left / 60 if left / 60 <= total * 1.25 else None
        source = "converted"
    if not left or left > 90 * 1440:
        values.pop("job_time_remaining", None)
        if elapsed is None:
            return
        if total and total > elapsed:
            left, source = total - elapsed, "slicer"
        elif progress is not None and 5 <= progress < 100 and elapsed >= 2:
            left, source = elapsed * (100 - progress) / progress, "progress"
        else:
            return
    if 0 < left <= 90 * 1440:
        values["job_time_remaining"] = Reading(str(round(left, 3)), "min")
        values["job_eta_source"] = Reading(source)
        eta = datetime.now(UTC) + timedelta(minutes=left)
        values["job_eta"] = Reading(eta.isoformat(timespec="seconds"))


def _light_report(data, model):
    """Slicer lists replace the previous set. A control reply updates just one lamp."""
    full = "lights" in data
    rows = data.get("lights", [data])
    if rows is None:
        rows = []
    if not isinstance(rows, list) or len(rows) > 16:
        return {}
    values = {}
    for row in rows:
        if not isinstance(row, dict):
            return {}
        kind = row.get("type") if full else row.get("type", 3 if model == KOBRA_X else "auto")
        if type(kind) not in (int, str) or str(kind) not in ("1", "2", "3", "auto"):
            continue
        if full and kind == "auto":
            continue
        key = f"light_{kind}"
        status = str(row.get("status", row.get("light"))).lower()
        if key in values or status not in ("1", "on", "true", "0", "off", "false"):
            return {}
        values[key] = Reading("on" if status in ("1", "on", "true") else "off")
    if full and (not rows or values):
        values["light_list"] = Reading("complete")
    return values


def report(payload: dict, model: str) -> dict[str, Reading | Drying | SpoolValue]:
    if payload.get("type") == "print" and payload.get("action") == "tip":
        code = payload.get("code")
        if type(code) is int and 10000 <= code <= 19999 and code != 10401:
            result = {"wb_tip": Reading(str(code))}
            task = str(_mapping(payload.get("data")).get("taskid", ""))
            if task.isascii() and task.isdigit() and len(task) <= 20:
                result["_task"] = Reading(task)
            return result
        return {}
    if payload.get("type") == "ota":
        return guide.ota(payload)
    if (payload.get("type") == "properties" and payload.get("action") in ("read", "report", "write")
            and payload.get("code") in (0, 200) and payload.get("state") not in ("failed", "error")):
        flags = guide.assistant(payload.get("data"))
        if flags:
            return {"wb_assist_" + k: Reading("on" if v else "off") for k, v in flags.items()}
    if payload.get("type") in ("video", "peripherie", "calibration", "extrudeControl"):
        return workbench.report(payload)
    if payload.get("code", 200) not in (200, 1):
        return {}
    action, state = payload.get("action"), payload.get("state")
    # A busy device need not have an active print job.
    if payload.get("type") == "status" and action == "workReport" and state in ("free", "busy"):
        return {"work_state": Reading(state)}
    if action == "onlineReport" and state in ("online", "offline"):
        return {"printer_online": Reading("on" if state == "online" else "off")}
    data = _mapping(payload.get("data"))
    if payload.get("type") == "light":
        if action not in ("query", "control") or data.get("ret_code", 0) not in (0, "0"):
            return {}
        if state != "done" and not (state is None and "lights" in data and payload.get("code") == 200):
            return {}
        return _light_report(data, model)
    if payload.get("type") in ("fan", "tempature") and state == "failed":
        return {}
    if payload.get("type") == "properties":
        if action not in ("write", "report") or state != "done" or payload.get("code", 200) != 200:
            return {}
    drying_report = (payload.get("type") == "multiColorBox" and state == "success"
                     and action in ("getInfo", "autoUpdateDryStatus", "setDry"))
    values = readings(data, model, partial=True, allow_drying=drying_report, dry_action=action)
    values.update(mqtt_spools(payload.get("type"), action, state, data, model))
    if payload.get("type") == "print":
        if not isinstance(state, str) or (state == "failed" and action not in (None, "start", "stop")):
            return values
        # Keep the existing job state stable for automations and command checks.
        phase = state if isinstance(state, str) and state in PREPARATION else None
        if phase:
            state = "preheating"
        elif state in ("stoped", "stopped", "canceled"):
            state = "cancelled"
        elif state == "resumed":
            state = "printing"
        elif state in ("pausing", "resuming"):
            phase = state
            state = "paused"
        elif state == "stopping":
            phase = state
        elif state == "levelling":
            state = "leveling"
        elif state == "updated" and (_number(data.get("progress")) or 0) > 0:
            state = "printing"
        values.update(job_readings(data, model, state))
        if phase:
            values["job_phase"] = Reading(phase)
            values.update(guide.phase_data(data, phase))
        task = str(data.get("taskid", ""))
        if values and task.isascii() and task.isdigit() and len(task) <= 20 and int(task):
            values["_task"] = Reading(task)
    return values
