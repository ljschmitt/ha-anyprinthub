"""Read-only Slicer workbench protocol. Keep transport data out of HA snapshots."""

from math import isfinite
import re

from .snapshot import Reading

HOME = "/v5/printer/home"
OPTIONS = "/v5/printer/settings/options"
DETAIL = "/v5/project/printHistory/detail"
REASONS = "/portal/index/reason"
QUEUE = "/farm/device/bulkProjectList"
PARAMS = {QUEUE: "printer_id", HOME: "printer_id", OPTIONS: "print_id", DETAIL: "task_id"}
# These are query IDs only. Never accept arbitrary orders or data from options.
QUERIES = {"accessories": 1231, "temperatures": 1222, "fans": 1241, "calibration": 1260, "extruder": 1262, "material": 1206}
FEATURES = {"fod_support", "calibration_support", "auto_leveling_support", "camera_timelapse_support",
            "vibration_compensation_support", "flow_calibration_support", "preheating_support"}
STEPS = {"pid_calibration", "shaper_calibration", "auto_leveling", "active_noise_reduction"}
VIDEO = {"pushStarted", "pushStopped", "pushFailed", "initFailed", "initSuccess", "connectError"}
FANS = ("fan_speed_pct", "aux_fan_speed_pct", "box_fan_level")


def obj(value):
    return value if isinstance(value, dict) else {}


def number(value, maximum, minimum=0):
    if type(value) not in (int, float, str):
        return None
    try:
        v = float(value)
    except (ValueError, OverflowError):
        return None
    return v if isfinite(v) and minimum <= v <= maximum else None


def code(value):
    return int(value) if type(value) in (str, int) and re.fullmatch(r"[1-9][0-9]{0,7}", str(value)) else None


def flag(value):
    if type(value) in (str, int, bool) and value in (0, 1, "0", "1"):
        return value in (1, "1")
    return None


def volume(raw):
    value = number(raw, 600)
    return int(value) if value is not None and value.is_integer() else None


def overview(data, pid, row):
    """Match the selected printer and its route before using optional V5 fields."""
    device = obj(obj(data).get("printer"))
    if (str(device.get("id")) != pid or not row.get("key") or device.get("key") != row.get("key")
            or str(device.get("model_id")) != str(row.get("machine_type"))):
        return {}
    from .guide import assistant
    from .materials import shelf
    result = {}
    if slots := shelf(device):
        result["_slots"] = slots
    if flags := assistant(device):
        result["assist"] = flags
    project = obj(device.get("project"))
    result["queue"] = flag(device.get("is_queue_task", row.get("is_queue_task"))) is True
    if "flush_volume" in device:
        result["flush"] = volume(device["flush_volume"])
    if project:
        result["_project"] = {key: project[key] for key in
                              ("id", "taskid", "estimate", "estimate_seconds", "flush_volume") if key in project}
    reason_value = project.get("reason_id", device.get("reason_id"))
    if flag(reason_value) is False:
        result["cleared"] = True
    features = device.get("features")
    if isinstance(features, list):
        result["features"] = sorted({f["name"] for f in features if isinstance(f, dict)
                                    and isinstance(f.get("name"), str) and f["name"] in FEATURES
                                    and flag(f.get("value"))})
    profile = obj(device.get("hardware_profile"))
    result["editable"] = flag(profile.get("editable"))
    heads = profile.get("value")
    if isinstance(heads, list) and 1 <= len(heads) <= 16:
        result["heads"] = len(heads)
        if len(heads) == 1:
            diameter = number(obj(heads[0]).get("diameter"), 5, 0.05)
            if diameter:
                result["diameter"] = diameter
    for key in ("has_camera", "has_udisk", "has_multi_color_box"):
        if (state := flag(device.get(key))) is not None:
            result[key] = state
    for part, limit in (("chamber", 160), ("hotbed", 180), ("nozzle", 550)):
        for mode in ("curr", "target"):
            key = f"{mode}_{part}_temp"
            value = number(obj(device.get("temperature")).get(key), limit, -40 if mode == "curr" else 0)
            if value is not None:
                result[key] = value
    for key in ("size_x", "size_y", "size_z"):
        if (size := number(obj(device.get("machine_data")).get(key), 3000, 1)) is not None:
            result[key] = size
    stats = obj(device.get("statistics"))
    if (count := number(stats.get("print_count"), 10**7)) is not None and count.is_integer():
        result["print_count"] = int(count)
    if (minutes := number(stats.get("print_total_minutes"), 10**8)) is not None:
        result["minutes"] = minutes
    if (reason := code(reason_value)):
        result["reason"] = reason
    result["update"] = flag(obj(device.get("version")).get("need_update"))
    flags = device.get("type_function_ids")
    result["part_skip"] = isinstance(flags, list) and any(str(x) == "48" for x in flags)
    return result


def choices(data):
    """Intersect the device list with tested combinations, ignoring vendor labels and URLs."""
    from . import hardware
    if not isinstance(data, dict):
        return {}
    result = {}
    for key, field in (("nozzle_selection", "nozzle_material"), ("build_plate_selection", "hotbed_material")):
        entries = data.get(field)
        if not isinstance(entries, list):
            continue
        valid = set()
        for row in entries:
            value = code(obj(row).get("value"))
            if field == "hotbed_material":
                valid.add(hardware.PLATES.get(value))
            elif isinstance(obj(row).get("children"), list):
                for size in row["children"]:
                    valid.add(hardware.nozzle(value, obj(size).get("value")))
        result[key] = [item for item in hardware.PROFILES[key] if item in valid]
    return result


def report(payload):
    """Project only fixed protocol labels, never free-form device errors."""
    kind, action, state = (payload.get(k) for k in ("type", "action", "state"))
    data = obj(payload.get("data"))
    if kind == "video" and isinstance(state, str) and state in VIDEO:
        return {"wb_video": Reading(state)}
    if payload.get("code", 200) not in (200, 1) or state in ("failed", "error"):
        return {}
    if kind == "peripherie" and action == "query" and state in ("done", "success", None):
        result = {}
        for name, keys in (("camera", ("camera", "has_camera")), ("usb", ("udisk", "has_udisk")),
                           ("ace", ("multiColorBox", "multi_color_box", "has_multi_color_box"))):
            for key in keys:
                value = data.get(key)
                if (present := flag(obj(value).get("value", value))) is not None:
                    result["peripheral_" + name] = Reading("on" if present else "off")
                    break
        return result
    if action not in ("getInfo", "query", "report", "auto", "update", "progress", "getStatus"):
        return {}
    result = {}
    if kind == "calibration":
        status = data.get("status")
        if status in ("running", "completed", "failed", "idle", "pending"):
            result["wb_calibration"] = Reading(status)
            step = data.get("current_item")
            if status == "running" and isinstance(step, str) and step in STEPS:
                result["wb_step"] = Reading(step)
            remain = number(data.get("remain_time_s"), 86400)
            if status == "running" and remain is not None:
                result["wb_remaining"] = Reading(str(int(remain)))
    elif kind == "extrudeControl":
        status = data.get("current_status")
        if type(status) in (int, str) and str(status) in ("0", "1", "2", "3"):
            result["wb_extruder"] = Reading(("idle", "heating", "extruding", "switching")[int(status)])
        if (loaded := flag(data.get("has_filaments"))) is not None:
            result["wb_filament"] = Reading("on" if loaded else "off")
        for key in ("index", "channel_index", "channel", "head_index", "head_channel_index"):
            channel = number(data.get(key), 31)
            if channel is not None and channel.is_integer():
                result["wb_channel"] = Reading(str(int(channel)))
                break
    return result


def reason_index(rows):
    if not isinstance(rows, list):
        return {}
    result = {}
    for row in rows[:5000]:
        key = code(obj(row).get("reason"))
        desc = obj(row).get("desc")
        if not key or not isinstance(desc, str):
            continue
        text = " ".join(desc.split())[:350]
        if not text or not text.isprintable() or re.search(r"[<>]|://", text):
            continue
        result[key] = {"text": text}
        url = row.get("help_url")
        if isinstance(url, str) and re.fullmatch(r"https://(?:wiki|help)\.anycubic\.com/[A-Za-z0-9_./%~-]{1,300}", url):
            result[key]["url"] = url
    return result


def task_detail(data, row):
    """Accept only the requested job in its original printer scope."""
    task = str(row.get("taskid") or row.get("id"))
    if (not isinstance(data, dict) or str(data.get("id")) != task
            or str(data.get("printer_id", row["printer_id"])) != str(row["printer_id"])):
        return {}
    for key in ("start_time", "end_time"):
        if row.get(key) and data.get(key) and str(row[key]) != str(data[key]):
            return {}
    out = {}
    params = obj(data.get("print_params"))
    sizes = obj(data.get("model_dimensions"))
    for source, key, upper in (
        (data, "layer_count", 1000000), (data, "nozzle_diameter", 5), (data, "estimated_time_s", 31536000),
        (sizes, "length", 3000), (sizes, "width", 3000), (sizes, "height", 3000),
        (params, "layer_height", 5), (params, "fill_density", 100),
        (params, "bed_temperature", 180), (params, "nozzle_temperature", 550),
    ):
        value = number(source.get(key), upper)
        if value is not None and (value > 0 or key == "fill_density"):
            out[key] = round(value, 3)
    if reason := code(data.get("reason_id")):
        out["reason"] = reason
    return out
