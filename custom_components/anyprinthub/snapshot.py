"""Pure, allowlisted snapshot projection. No source attributes are forwarded."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite

from .capabilities import RESIN
from .spools import SpoolValue, inventory


@dataclass(frozen=True, slots=True)
class Reading:
    value: str
    unit: str | None = None


@dataclass(frozen=True, slots=True)
class Drying:
    """Keep the state, target and minutes from one box report together."""
    active: bool
    target: float | None = None
    remaining: int | None = None
    total: int | None = None
    raw_duration: int | None = None
    periodic: bool = False

    def elapsed(self, seconds: float) -> Drying:
        if not self.active or not self.remaining:
            return self
        minutes = self.remaining - int(max(0, seconds) // 60)
        return Drying(True, self.target, minutes, self.total) if minutes > 0 else Drying(False)


DRYING_KEYS = ("dry_status", "secondary_dry_status")


# Map semantic keys to fixed output keys, independent of user-defined entity names.
METRICS = {
    **{key: key for key in RESIN},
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
    "box_fan_level": "box_fan_level",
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
ENUMS = {"job_eta_source", "job_state", "job_phase", "build_plate_type", "nozzle_material"}
KEYS = set(METRICS) | ENUMS | {"printer_online", "work_state", *DRYING_KEYS}
UNITS = {"°C", "°F", "K", "mm", "in", "%", "g", "kg", "lb", "s", "min", "h", "d"}


def project(readings: Mapping[str, Reading | Drying | SpoolValue]) -> tuple[str | None, dict]:
    """Suppress stale readings while offline and preserve legitimate zeros."""
    online = readings.get("printer_online")
    if online is None or online.value not in {"on", "off"}:
        return None, {}
    if online.value == "off":
        return "offline", {}

    attributes = {}
    if groups := inventory(readings):
        attributes["filament"] = groups
    for key in DRYING_KEYS:
        dry = readings.get(key)
        if not isinstance(dry, Drying):
            continue
        attributes[f"{key}_is_drying"] = dry.active
        if not dry.active or dry.target is not None:
            attributes[f"{key}_target_temperature"] = dry.target if dry.active else 0
            attributes[f"{key}_target_temperature_unit"] = "°C"
        if not dry.active or dry.total is not None:
            attributes[f"{key}_total_duration"] = dry.total if dry.active else 0
            attributes[f"{key}_total_duration_unit"] = "min"
        if not dry.active or dry.remaining is not None:
            attributes[f"{key}_remaining_time"] = dry.remaining if dry.active else 0
            attributes[f"{key}_remaining_time_unit"] = "min"
    for key in ("job_name", "job_eta"):
        if (item := readings.get(key)) and item.value and len(item.value) <= 160 and item.value.isprintable():
            attributes[key] = item.value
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
