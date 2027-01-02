"""Slicer material families, color suggestions, print checks and Kobra X shelf metadata."""
import json
import re

from . import spools

# Only these explicitly known variants share a family. No prefix matching for composites.
FAMILIES = {
    "PLA": ("PLA", "PLA High Speed", "PLA+", "PLA +", "PLA Matte", "PLA Silk", "PLA Translucent"),
    "PETG": ("PETG", "PETG High Speed", "PETG Translucent"),
}
FAMILY = {variant.casefold(): base for base, variants in FAMILIES.items() for variant in variants}
PROFILES = {
    "anycubic": ["PLA", "PLA High Speed", "PLA+", "PLA Matte", "PLA Silk", "PLA Translucent",
                 "PLA Glow", "PLA Metal", "PLA Wood", "PLA-CF", "PETG", "PETG High Speed",
                 "PETG Translucent", "PETG-CF", "ABS", "ASA", "PVA", "TPU 95A", "TPU for ACE"],
    "generic": ["PETG"],
}
# Kobra X, 0.4 mm hardened steel. Display only. Never change sliced temperatures.
REFERENCE = {"PLA": 205, "PLA High Speed": 220, "PLA+": 210, "PLA Silk": 230, "PLA Translucent": 205,
             "PETG": 230, "PETG High Speed": 240, "PETG Translucent": 230, "ABS": 270, "ASA": 270}
PLATES = {"textured pei plate": "textured_pei_plate", "smooth transfer plate": "smooth_transfer_plate",
          "low temperature plate": "low_temperature_plate"}


def match(requested, loaded):
    if not requested:
        return "unknown"
    if not loaded:
        return "blocked"
    a, b = requested.casefold(), loaded.casefold()
    if a == b:
        return "exact"
    if a in FAMILY and FAMILY[a] == FAMILY.get(b):
        return "variant"
    return "blocked"


def distance(a, b):
    # Red-mean weighted RGB distance. Green contributes more than blue.
    r, g, blue = (x - y for x, y in zip(a, b, strict=True))
    mean = (a[0] + b[0]) / 512
    return (2 + mean) * r * r + 4 * g * g + (3 - mean) * blue * blue


def suggestions(paints, slots):
    """Suggest, never confirm. Prefer separate spools for distinct paint colors."""
    result = [None] * len(paints)
    used, grams = {}, {}
    for i, paint in enumerate(paints):
        if not paint.get("color") or not paint.get("material"):
            continue
        candidates = []
        for slot in slots:
            n = slot["slot"]
            kind = slot["matches"][i]
            if kind not in ("exact", "variant") or not slot.get("color"):
                continue
            if n in used and used[n] != paint["color"]:
                continue
            need = grams.get(n, 0) + (paint.get("grams") or 0)
            if slot.get("remaining_g") is not None and (not slot["remaining_g"] or slot["remaining_g"] < need):
                continue
            candidates.append((distance(paint["color"], slot["color"]), kind != "exact", n))
        if candidates:
            n = result[i] = min(candidates)[2]
            used[n] = paint["color"]
            grams[n] = grams.get(n, 0) + (paint.get("grams") or 0)
    return result


def diameter(value):
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    if type(value) in (str, float, int) and re.fullmatch(r"[01](?:[.]\d{1,3})?", str(value)):
        v = float(value)
        if 0.1 <= v <= 1.5:
            return v
    return None


def requirements(row):
    params = row.get("slice_param")
    if isinstance(params, str) and len(params) <= 65536:
        try:
            params = json.loads(params)
        except (ValueError, RecursionError):
            params = {}
    params = params if isinstance(params, dict) else {}
    nozzle = diameter(row.get("nozzle_diameter")) or diameter(params.get("nozzle_diameter"))
    if not nozzle:
        labels = row.get("printer_names")
        name = labels[0] if isinstance(labels, list) and len(labels) == 1 else row.get("printer_settings_id")
        if isinstance(name, str) and (m := re.search(r"\b(0[.]\d{1,3})\s*(?:mm\s*)?nozzle$", name, re.I)):
            nozzle = diameter(m[1])
    plate = row.get("curr_bed_type") or params.get("curr_bed_type") or row.get("build_plate_type")
    plate = PLATES.get(plate.replace("_", " ").strip().lower()) if isinstance(plate, str) else None
    return {"nozzle": nozzle, "plate": plate}


def preflight(item, values):
    expected = item.get("_requirements") or {}
    actual = {"nozzle": diameter(getattr(values.get("nozzle_diameter"), "value", None)),
              "plate": getattr(values.get("build_plate_type"), "value", None)}
    checks = {}
    for key, current in actual.items():
        wanted = expected.get(key)
        state = "unknown" if not wanted or not current else "match" if current == wanted else "mismatch"
        checks[key] = dict(state=state, current=current, expected=wanted)
    return checks


def colors(raw):
    if (isinstance(raw, list) and 1 <= len(raw) <= 4 and all(
            isinstance(c, list) and len(c) == 4 and all(type(x) is int and 0 <= x <= 255 for x in c)
            for c in raw)):
        return raw
    return None


def shelf(device):
    """Use physical box IDs, never a UI tab or a print mapping index."""
    source = device.get("material_shelves")
    if not isinstance(source, dict) or not isinstance(source.get("multi_color_box"), list):
        return {}
    boxes = source["multi_color_box"]
    result = {}
    has_ace = any(isinstance(b, dict) and spools._integer(b.get("id")) in (0, 1, 2, 3) for b in boxes)
    for box, b in spools._indexed(boxes, "id", (-1, 0, 1)).items():
        if not isinstance(b.get("slots"), list):
            continue
        for index, slot in spools._indexed(b["slots"], "index", range(4)).items():
            if (box == -1 and has_ace and index == 3) or spools._integer(slot.get("status")) != 5:
                continue
            rgb = spools._rgb(slot.get("color"))
            if not rgb or not (material := spools._material(slot.get("type"))):
                continue
            group = colors(slot.get("color_group"))
            icon = spools._integer(slot.get("icon_type", 0))
            if "color_group" not in slot and icon == 0:
                group = [[*rgb, 255]]
            raw_brand = slot.get("brand_name")
            brand = "anycubic" if raw_brand in ("anycubic", "Anycubic") else None
            if raw_brand in ("generic", "Generic") or raw_brand == "custom" and slot.get("material_name") == "Generic":
                brand = "generic"
            allowed = (spools._integer(slot.get("edit_status")) == 1 and not slot.get("sku")
                       and not spools._tag(slot) and (brand is not None or not raw_brand)
                       and group is not None and group[0][:3] == list(rgb)
                       and ((icon == 0 and len(group) == 1) or (icon in (1, 2) and len(group) >= 2)
                            or (icon == 3 and len(group) == 2)))
            result[box, index + 1] = dict(material=material, brand=brand, colors=group or [[*rgb, 255]],
                                          icon=icon, editable=allowed, color=list(rgb))
    return result


def selection(box, slot, data):
    if (type(box) is not int or box not in (-1, 0, 1) or type(slot) is not int or slot not in range(1, 5)
            or not isinstance(data, dict) or data.keys() != {"material", "brand", "colors", "icon"}):
        raise ValueError
    group = colors(data["colors"])
    brand, material, icon = data["brand"], data["material"], data["icon"]
    if (not isinstance(brand, str) or material not in PROFILES.get(brand, ())
            or not group or type(icon) is not int or icon not in (0, 1, 2, 3)
            or (icon == 3 and len(group) != 2)
            or (icon == 0) != (len(group) == 1) or any(c[3] not in (0, 255) for c in group)
            or any(c[3] == 0 and (len(group) != 1 or c[:3] not in ([0, 0, 0], [255, 255, 255])) for c in group)):
        raise ValueError
    info = dict(index=slot-1, type=material, color=group[0][:3], color_group=group, icon_type=icon,
                edit_status=1, status=5, sku="", brand_name="anycubic")
    if brand == "generic":
        info.update(brand_name="custom", material_name="Generic")
    return {"multi_color_box": [{"id": box, "slots": [info]}]}
