"""Bounded projections for the printer assistant, job phases and firmware."""
import re

from .snapshot import Reading
from .workbench import code, flag, number, obj

FILE_DETAILS = "/v3/printer/getPrinterFileDetails"
OPTIONS = ("belt", "lost_step", "refill", "break", "jam", "remaining")
FLAGS = dict(zip(("belt_detection", "lost_step_detection", "auto_feed", "filament_break_alert",
                  "filament_jam_alert", "remaining_amount_detection", "print_result_photo", "ai_detect"),
                 (*OPTIONS, "photo", "ai"), strict=True))
STATES = {"downloading": "download", "updating": "install", "update-success": "done",
          "updateSuccessProcessed": "done", "updateFailedProcessed": "failed", "failed": "failed",
          "update-failed": "failed"}


def assistant(data):
    data = obj(data)
    task = obj(obj(data.get("project")).get("task_settings"))
    flags = {}
    for src in (data, task, obj(task.get("print_assist")), obj(obj(data.get("project")).get("print_assist")),
                obj(data.get("print_assist"))):
        for key, name in FLAGS.items():
            if (value := flag(src.get(key))) is not None:
                flags[name] = value
    items = data.get("assistant_settings")
    if isinstance(items, dict):
        items = items.get("value")
    if isinstance(items, list):
        for row in items[:32]:
            option = obj(row).get("option")
            value = flag(obj(row).get("value"))
            if type(option) in (str, int) and str(option) in ("0", "1", "2", "3", "4", "5") and value is not None:
                flags[OPTIONS[int(option)]] = value
    return flags


def version(value):
    return value if isinstance(value, str) and re.fullmatch(r"[vV]?[0-9]{1,5}(?:\.[0-9]{1,5}){1,5}(?:-[a-zA-Z0-9.]{1,12})?", value) else None


def firmware(raw):
    result = {}
    boxes = raw.get("multi_color_box_version")
    rows = [("printer", obj(raw.get("version")))]
    if isinstance(boxes, list):
        for box in boxes[:8]:
            index = str(obj(box).get("box_id"))
            if index in ("0", "1"):
                rows.append(("ace" + index, box))
    for label, item in rows:
        current = version(item.get("firmware_version"))
        target = version(item.get("target_version") or item.get("latest_version"))
        needed = flag(item.get("need_update"))
        if current:
            result[label] = {"current": current, "needed": needed,
                             "target": target if needed is True and target != current else None}
    return result


def ota(payload):
    data = obj(payload.get("data"))
    box = str(data.get("box_id", ""))
    if box not in ("", "0", "1") or payload.get("code") not in (0, 200):
        return {}
    key = "wb_ota_" + ("ace" + box if box else "printer")
    if payload.get("action") in ("reportVersion", "report_version") and (current := version(data.get("firmware_version"))):
        return {key: Reading("version:" + current)}
    stage = STATES.get(str(payload.get("state")))
    if payload.get("action") != "update" or not stage:
        return {}
    progress = number(data.get("current_progress" if stage == "install" else "progress"), 100)
    suffix = ":" + str(int(progress)) if stage in ("download", "install") and progress is not None else ""
    return {key: Reading(stage + suffix)}


def phase_data(data, phase):
    result = {}
    if phase in ("nozzle_heating", "hotbed_heating", "preheating"):
        target = number(data.get("target_temp"), 180 if phase == "hotbed_heating" else 550, 1)
        if target is not None:
            result["wb_phase_target"] = Reading(str(target))
    if phase and "filament" in phase:
        for key in ("unit_no", "channel_no"):
            val = number(data.get(key), 16)
            if val is not None and val.is_integer():
                result["wb_" + key] = Reading(str(int(val)))
    return result


def enrich(home, detail):
    home["firmware"] = firmware(detail)
    home["assist"] = {**assistant(detail), **home.get("assist", {})}
    reason = code(detail.get("reason_id"))
    if reason and "reason" not in home and not home.get("cleared"):
        home["reason"] = reason


def view(home, current, out):
    devices = {k: v.copy() for k, v in home.get("firmware", {}).items()}
    flags = home.get("assist", {}).copy()
    phase = getattr(current.get("job_phase"), "value", None)
    if phase not in ("nozzle_heating", "hotbed_heating", "preheating"):
        out.pop("phase_target", None)
    if not phase or "filament" not in phase:
        out.pop("unit_no", None)
        out.pop("channel_no", None)
    for key in list(out):
        if key.startswith("assist_"):
            flags[key[7:]] = out.pop(key) == "on"
        if key.startswith("ota_"):
            item = devices.setdefault(key[4:], {})
            state, _, value = out.pop(key).partition(":")
            if state == "version":
                item["current"] = value
                if value == item.get("target"):
                    item.update(needed=False, target=None)
            else:
                item["stage"] = state
                if value:
                    item["progress"] = int(value)
    if devices:
        out["firmware"] = devices
    if flags:
        out["assist"] = flags


def part_ids(items, empty=False):
    """Match the manufacturer's list without ever converting labels into commands."""
    return (isinstance(items, list) and (empty or bool(items)) and len(items) <= 128
            and all(type(x) in (str, int) and re.fullmatch(r"[\w .()+-]{1,96}", str(x))
                    and str(x).strip() for x in items)
            and len({str(x) for x in items}) == len(items))
