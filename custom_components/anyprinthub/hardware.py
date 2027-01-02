"""Model and project specific control options, independent of HA and MQTT."""

import re
from math import isfinite

from .models import KOBRA_X
from .telemetry import PLATES, mode_title

NOZZLES = {
    "steel_04": (2, "0.4"), "steel_06": (2, "0.6"), "steel_08": (2, "0.8"),
    "brass_02": (1, "0.2"), "brass_025": (1, "0.25"), "brass_04": (1, "0.4"),
    "brass_06": (1, "0.6"), "brass_08": (1, "0.8"),
}
PLATE_CODES = {name: code for code, name in PLATES.items()}
PROFILES = {"nozzle_selection": NOZZLES, "build_plate_selection": PLATE_CODES}
LIGHT_TYPES = {"camera_light": 3, "box_light": 2, "printhead_light": 1}
LIGHTS = tuple(LIGHT_TYPES)
TEMPS = {"target_nozzle_temp": "nozzle_temp_limit", "target_hotbed_temp": "hotbed_temp_limit"}
FANS = ("fan_speed_pct", "aux_fan_speed_pct", "box_fan_level")
SPEED = "print_speed_mode"
TUNING = (*TEMPS, *FANS, SPEED)
ACTIONS = (*PROFILES, *LIGHTS, *TUNING)
# Input limits for the HA actions, not manufacturer presets or firmware ranges.
RESIN_LIMITS = {"on_time": (0.001, 60), "off_time": (0, 60),
                "bottom_time": (0.001, 180), "bottom_layers": (0, 100)}


def resin_number(key, value):
    if key not in RESIN_LIMITS or type(value) not in (int, float, str):
        return None
    if not re.fullmatch(r"[0-9]{1,3}(?:[.][0-9]{1,3})?", str(value)):
        return None
    number = float(value)
    low, high = RESIN_LIMITS[key]
    if not low <= number <= high:
        return None
    if key == "bottom_layers":
        return int(number) if number.is_integer() else None
    return number



def integer(value, maximum=100):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,4}(?:\.0+)?", value):
        value = int(value.split(".")[0])
    if type(value) is float and isfinite(value) and value.is_integer():
        value = int(value)
    return value if type(value) is int and 0 <= value <= maximum else None


def nozzle(material, diameter):
    if type(material) is not int or type(diameter) not in (float, str, int):
        return None
    try:
        return next((name for name, (m, size) in NOZZLES.items()
                     if material == m and float(diameter) == float(size)), None)
    except (ValueError, OverflowError):
        return None


def profile_value(action, raw):
    if action == "build_plate_selection":
        plate = raw.get("hotbed_settings")
        code = plate.get("material") if isinstance(plate, dict) else None
        return PLATES.get(code) if type(code) is int else None
    head = raw.get("hardware_settings")
    if action == "nozzle_selection" and isinstance(head, dict):
        return nozzle(head.get("material"), head.get("diameter"))
    return None


def channels(raw):
    count = raw.get("head_channel_count")
    state = raw.get("device_state")
    if (type(count) is int and count > 0 and type(state) is int and state == 0
            and raw.get("device_status") == "online"):
        return count
    return None


def lights(profile, values):
    """Explicit Slicer light lists take precedence over model capability flags."""
    flags = profile.functions or ()
    result = {key: kind for key, kind in LIGHT_TYPES.items() if f"light_{kind}" in values}
    if "light_list" not in values:
        if profile.model.number == KOBRA_X or 40 in flags:
            result["camera_light"] = 3
        if 41 in flags:
            result["box_light"] = 2
    return result


def tuning(job, values):
    """Only expose supported values in a matching FDM print. No guessed presets."""
    result = {}
    temp = job.get("temp")
    limits = temp.get("limit") if isinstance(temp, dict) else None
    for action, key in TEMPS.items():
        limit = limits.get(key) if isinstance(limits, dict) else None
        if not isinstance(limit, list) or len(limit) != 2:
            continue
        ceiling = 350 if action == "target_nozzle_temp" else 150
        low, high = (integer(n, ceiling) for n in limit)
        current = integer(getattr(values.get(action), "value", None), ceiling)
        if None not in (low, high, current) and low < high and low <= current <= high:
            result[action] = {"current": current, "min": low, "max": high}
    for action in FANS:
        current = integer(getattr(values.get(action), "value", None))
        if current is not None:
            result[action] = {"current": current, "min": 0, "max": 100}
    modes = job.get("print_speed_model_des")
    current = integer(getattr(values.get(SPEED), "value", None), 255)
    options = {}
    if isinstance(modes, list) and 1 < len(modes) <= 32:
        for record in modes:
            mode = integer(record.get(SPEED), 255) if isinstance(record, dict) else None
            if mode is None or str(mode) in options:
                return result
            options[str(mode)] = mode_title(str(mode), [record])
        if str(current) in options:
            result[SPEED] = {"current": current, "options": options}
    return result


def accepts(action, value, item):
    if not item or item.get("locked") or item.get("current") == value:
        return False
    if action in RESIN_LIMITS:
        return type(value) in (float, int) and resin_number(action, value) is not None
    if action in LIGHTS:
        return type(value) is bool
    if action in PROFILES:
        return isinstance(value, str) and value in PROFILES[action] and value in item.get("options", ())
    if type(value) is not int:
        return False
    if action == SPEED:
        return str(value) in item["options"]
    return action in TUNING and item["min"] <= value <= item["max"]


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,19}", value) is not None


def order(pid, action, value, *, project=None, count=None, light=None):
    if not identifier(pid) or (action not in ACTIONS and action not in RESIN_LIMITS):
        raise ValueError("Invalid target")
    base = {"printer_id": int(pid)}
    if action in PROFILES:
        if type(count) is not int or count < 1 or not isinstance(value, str) or value not in PROFILES[action]:
            raise ValueError("Invalid hardware selection")
        data = {"head_channel_count": count}
        if action == "nozzle_selection":
            material, size = NOZZLES[value]
            data["hardware_settings"] = {"diameter": size, "material": material}
        else:
            data["hotbed_settings"] = {"material": PLATE_CODES[value]}
        return {**base, "order_id": 1253, "data": data}
    if action in LIGHTS:
        if type(light) is not int or light != LIGHT_TYPES[action] or type(value) is not bool:
            raise ValueError("Invalid light")
        return {**base, "order_id": 1233, "project_id": 0,
                "data": {"type": light, "status": int(value), "brightness": 100 if value else 0}}
    if action in RESIN_LIMITS:
        parsed = resin_number(action, value)
        if parsed is None or not identifier(project):
            raise ValueError("Invalid exposure setting")
        return {**base, "order_id": 6, "project_id": int(project), "data": {"settings": {action: parsed}}}
    ceiling = {"target_nozzle_temp": 350, "target_hotbed_temp": 150, SPEED: 255}.get(action, 100)
    if not identifier(project) or type(value) is not int or not 0 <= value <= ceiling:
        raise ValueError("Invalid print setting")
    return {**base, "order_id": 6, "project_id": int(project), "data": {"settings": {action: value}}}
