"""Passive device capabilities. Advertised functions do not grant command access."""

from dataclasses import dataclass

from .models import ACE_2_PRO, Model, identify, model_number

FUNCTIONS = {
    1: "axle_movement", 2: "file_manager", 3: "exposure_test", 7: "lcd_peer_video",
    13: "fdm_axis_move", 22: "fdm_peer_video", 26: "device_startup_self_test",
    27: "print_startup_self_test", 28: "automatic_operation", 29: "residue_clean",
    30: "novice_guide", 31: "release_film", 32: "task_mode",
    33: "lcd_intelligent_materials_box", 34: "lcd_auto_out_in_materials",
    35: "m7pro_automatic_operation", 36: "ai_detection", 37: "auto_leveler",
    38: "vibration_compensation", 39: "time_lapse", 40: "video_light", 41: "box_light",
    2006: "multi_color_box",
}
RESIN = {
    "job_on_time": ("on_time", "s"), "job_off_time": ("off_time", "s"),
    "job_bottom_time": ("bottom_time", "s"), "job_bottom_layers": ("bottom_layers", None),
    "job_z_up_height": ("z_up_height", "mm"), "job_z_up_speed": ("z_up_speed", None),
    "job_z_down_speed": ("z_down_speed", None), "job_model_height": ("model_hight", "mm"),
    "job_anti_alias_count": ("anti_count", None), "job_z_thick": ("z_thick", None),
}
FDM = {
    "filament_low", "curr_nozzle_temp", "curr_hotbed_temp", "target_nozzle_temp", "target_hotbed_temp",
    "job_speed_mode", "print_speed_mode", "print_speed_pct", "fan_speed_pct", "aux_fan_speed_pct",
    "box_fan_level", "nozzle_material", "nozzle_diameter", "build_plate_type", "material_rack_spools",
}
PERIPHERALS = {"camera": "camera", "udisk": "usb", "multiColorBox": "ace"}


def filament_key(key):
    return key in FDM or key.startswith(("spool:", "ace_", "dry_status", "secondary_ace_", "secondary_dry_status"))


def _functions(raw):
    if not isinstance(raw, list):
        return None
    ids = {int(number) for value in raw if (number := model_number(value))}
    return frozenset(ids) if ids or not raw else None


def _boxes(raw):
    """Only explicit IDs identify an accessory. A single object may be a partial response."""
    result = {}
    boxes = [raw] if isinstance(raw, dict) else raw
    if isinstance(boxes, list):
        for item in boxes:
            if not isinstance(item, dict):
                continue
            index = item.get("id")
            if type(index) not in (str, int) or str(index) not in ("-1", "0", "1"):
                continue
            index = int(index)
            identity = model_number(item.get("model_id"))
            if item.get("model") in ("ACE 1 Pro", "ACE Pro") and identity != ACE_2_PRO:
                identity = "ace_1_pro"
            result[index] = identity if index not in result else ""
    return result


@dataclass(frozen=True)
class Profile:
    model: Model = Model()
    functions: frozenset[int] | None = None
    boxes: tuple[tuple[int, str], ...] = ()
    complete: bool = False

    def permits(self, key, observed=False):
        if self.model.technology == "resin" and (key.startswith("wb_fan") or key in
                {"wb_extruder", "wb_filament", "wb_calibration", "wb_step", "peripheral_ace"}):
            return False
        if key in RESIN:
            return self.model.technology == "resin"
        if filament_key(key):
            return self.model.technology == "fdm" or (
                self.model.technology == "unknown" and not self.model.conflict and observed
            )
        return True

    def filter_values(self, values):
        return {key: value for key, value in values.items() if self.permits(key, True)}

    def describe(self, values, attrs, online):
        """Return fixed semantic fields only, never raw names, keys, IDs of devices or payloads."""
        model = self.model
        flags = self.functions
        result = {
            "model": model.label, "model_id": model.number or None, "technology": model.technology,
            "firmware": model.firmware, "conflict": model.conflict, "online": online,
            "functions": [name for n, name in FUNCTIONS.items() if n in flags] if flags is not None else None,
            "unknown_functions": len(flags.difference(FUNCTIONS)) if flags is not None else 0,
        }
        if model.observation_only:
            result["observation_only"] = True
        if not online:
            return result
        for key in PERIPHERALS.values():
            if reading := values.get("peripheral_" + key):
                result[key] = reading.value == "on"
        if model.technology == "resin" or model.conflict:
            result.pop("ace", None)
            return result
        layout = attrs.get("filament", {})
        devices = dict(self.boxes)
        units = {}
        for index, prefix in enumerate(("", "secondary_")):
            group = layout.get(prefix + "ace_spools")
            has_measurement = any(prefix + k in attrs for k in (
                "ace_temperature", "dry_status_is_drying", "ace_humidity"))
            if group or index in devices or has_measurement:
                version = devices.get(index)
                pro = version == ACE_2_PRO or prefix + "ace_humidity" in attrs or values.get(f"spool:{index}:pro")
                units[str(index)] = "ace_2_pro" if pro else "ace_1_pro" if version == "ace_1_pro" else "ace"
        if units:
            result["ace"] = True
        elif self.complete:
            result.setdefault("ace", False)
        result["units"] = units
        rack = layout.get("material_rack_spools", {}).get("source")
        if rack:
            result["holder"] = rack
        if layout:
            result["slots"] = sum(not slot.get("reserved_by_ace") for group in layout.values()
                                  for slot in group["spool_info"])
        return result


def detect(row, detail=None, previous=None):
    detail = detail or {}
    model = identify(row, detail, previous.model if previous else None)
    if not previous or previous.model != model:
        previous = Profile()
    flags = _functions(detail.get("type_function_ids"))
    if flags is None:
        flags = _functions(row.get("type_function_ids"))
    if flags is None:
        flags = previous.functions
    raw, extra = row.get("multi_color_box"), detail.get("multi_color_box")
    boxes = _boxes(raw)
    if isinstance(extra, list):
        boxes = _boxes(extra)
    elif isinstance(extra, dict):
        boxes.update(_boxes(extra))
    complete = isinstance(extra, list) or isinstance(raw, list)
    if complete and not boxes and (extra if isinstance(extra, list) else raw):
        complete = False  # Non-empty but unidentifiable, not evidence that an ACE was removed.
    if not complete and not boxes and not raw and not extra:
        return Profile(model, flags)
    return Profile(model, flags, tuple(sorted(boxes.items())), complete)
