"""Pure, allowlisted snapshot projection. No source attributes are forwarded."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True, slots=True)
class Reading:
    value: str
    unit: str | None = None


# Map semantic keys to fixed output keys, independent of user-defined entity names.
METRICS = {
    "curr_nozzle_temp": "nozzle_temperature",
    "curr_hotbed_temp": "bed_temperature",
    "ace_current_temperature": "ace_temperature",
    "secondary_ace_current_temperature": "secondary_ace_temperature",
    "ace_humidity": "ace_humidity",
    "secondary_ace_humidity": "secondary_ace_humidity",
    "target_nozzle_temp": "target_nozzle_temperature",
    "target_hotbed_temp": "target_bed_temperature",
    "fan_speed_pct": "fan_speed_pct",
    "aux_fan_speed_pct": "aux_fan_speed_pct",
    "print_speed_pct": "print_speed_pct",
    "job_time_elapsed": "job_time_elapsed",
    "job_time_remaining": "job_time_remaining",
    "job_current_layer": "job_current_layer",
    "job_total_layers": "job_total_layers",
    "job_progress": "progress",
    "print_count": "print_count",
    "total_print_time": "total_print_time",
    "total_material_used": "total_material_used",
    "nozzle_diameter": "nozzle_diameter",
}
ENUMS = {"job_state", "build_plate_type", "nozzle_material"}
KEYS = set(METRICS) | ENUMS | {"printer_online", "work_state"}
UNITS = {"°C", "°F", "K", "mm", "in", "%", "g", "kg", "lb", "s", "min", "h", "d"}


def project(readings: Mapping[str, Reading]) -> tuple[str | None, dict]:
    """Suppress stale readings while offline and preserve legitimate zeros."""
    online = readings.get("printer_online")
    if online is None or online.value not in {"on", "off"}:
        return None, {}
    if online.value == "off":
        return "offline", {}

    attributes = {}
    work = readings.get("work_state")
    if work and work.value in ("free", "busy"):
        attributes["work_state"] = work.value
    for key in ENUMS:
        if item := readings.get(key):
            text = item.value.lower()
            if text not in {"unknown", "unavailable", "unmapped", "none"} and re.fullmatch(
                r"[a-z][a-z0-9_ -]{0,47}", text
            ):
                attributes[key] = text
    for key, name in METRICS.items():
        if not (item := readings.get(key)):
            continue
        try:
            number = float(item.value)
        except (ValueError, TypeError, OverflowError):
            continue
        if not isfinite(number):
            continue
        if key in {"job_progress", "ace_humidity", "secondary_ace_humidity", "fan_speed_pct", "aux_fan_speed_pct"} and not 0 <= number <= 100:
            continue
        if key == "print_count" and (number < 0 or not number.is_integer()):
            continue
        if key in {"total_print_time", "total_material_used", "nozzle_diameter"} and number < 0:
            continue
        attributes[name] = int(number) if number.is_integer() else number
        if item.unit in UNITS:
            attributes[f"{name}_unit"] = item.unit
    return "online", attributes
