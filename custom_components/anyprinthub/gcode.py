"""Read bounded slicer comments locally. Never interpret macros or execute toolpaths."""

from base64 import b64decode, b64encode
import gzip
import json
import re
import zlib

from . import files, materials, spools
from .models import LABELS

MIB = 1024 * 1024
MAX_BYTES = 100 * MIB
MAX_DECODED = 256 * MIB
SUFFIXES = (".gcode", ".gcode.gz")
MOVE = re.compile(rb"(?im)^[ \t]*G(?:0?1|0?2|0?3)\s+(?=[^;\r\n]*[XY][-+.\d])[^;\r\n]*E[-+.\d]")
THUMB = re.compile(rb"(?im)^;[ \t]*thumbnail(?:_jpe?g|_png)? begin [^\r\n]*\r?\n((?:;[ \t]*[a-z0-9+/=]{1,256}[ \t]*\r?\n)+)")
FIELD = re.compile(r"^;\s*([a-zA-Z0-9 _()\[\]]{1,80})\s*[:=]\s*(.+)$")
DURATION = re.compile(r"(?i)(\d{1,6})\s*([dhms])")


def _sample(stream):
    head = bytearray()
    tail = bytearray()
    size = 0
    extrusion = False
    last = b""
    while block := stream.read(256 * 1024):
        size += len(block)
        if size > MAX_DECODED or b"\0" in block:
            raise ValueError
        if not extrusion:
            extrusion = MOVE.search(last + block) is not None
            last = block[-512:]
        head.extend(block[:max(0, 3 * MIB - len(head))])
        tail.extend(block)
        if len(tail) > MIB:
            del tail[:-MIB]
    if not extrusion:
        raise ValueError
    return bytes(head) if size == len(head) else bytes(head + b"\n" + tail)


def _picture(sample):
    best = None
    for match in THUMB.finditer(sample):
        raw = re.sub(rb"[;\s]", b"", match[1])
        if len(raw) > 2 * MIB or best and len(raw) <= len(best):
            continue
        best = raw
    if best:
        from .image import thumbnail

        try:
            picture = thumbnail(b64decode(best, validate=True))
            if picture and len(picture) <= MIB:
                return b64encode(picture).decode("ascii")
        except ValueError:
            pass
    return None


def _seconds(values):
    raw = values.get("time", "")
    if raw.isdecimal() and len(raw) < 9:
        return int(raw)
    for k in ("estimated_printing_time_normal_mode", "estimated_printing_time", "model_printing_time", "print_time"):
        raw = values.get(k, "").split(";")[0]
        if raw and not DURATION.sub("", raw).strip():
            return sum(int(n)*{"d":86400,"h":3600,"m":60,"s":1}[u.lower()] for n,u in DURATION.findall(raw))
    return None


def _list(values, key):
    raw = values.get(key, "")
    if not raw:
        return []
    parts = re.split("[,;]", raw)
    if len(parts) > 16:
        raise ValueError
    return [s.strip(' "') for s in parts]


def _quantities(values, key):
    result = []
    for value in _list(values, key):
        if not re.fullmatch(r"\d{1,9}(?:\.\d{1,12})?", value):
            raise ValueError
        result.append(float(value))
    return result


def _colors(values):
    weights = _quantities(values, "filament_used_g")
    materials = _list(values, "filament_type")
    colors = _list(values, "filament_colour") or _list(values, "filament_color")
    if values.get("paint_info") or values.get("paint_infos"):
        rows = json.loads(values.get("paint_info") or values["paint_infos"])
        if not isinstance(rows, list) or not 1 <= len(rows) <= 16:
            raise ValueError
        paints = files.paints({"paint_infos": rows})
        for paint in paints:
            index = paint["index"]
            if weights:
                if index >= len(weights):
                    raise ValueError
                paint["grams"] = weights[index]
        if weights and any(g and i not in {p["index"] for p in paints} for i, g in enumerate(weights)):
            raise ValueError
        return paints
    result = []
    for i in range(max(len(weights), len(materials), len(colors))):
        color = colors[i] if i < len(colors) else ""
        rgb = list(bytes.fromhex(color[1:7])) if re.fullmatch(r"#[a-fA-F0-9]{6}(?:[a-fA-F0-9]{2})?", color) else None
        result.append(dict(index=i, grams=weights[i] if i < len(weights) else None, color=rgb,
                           material=spools._material(materials[i]) if i < len(materials) else None))
    return result


def _printer(raw):
    name = " ".join(raw.casefold().replace("-", " ").replace("_", " ").strip(' "').split()).removeprefix("anycubic ")
    name = re.sub(r"\s+(?:0[.]\d+(?:\s*mm)?(?: nozzle)?|nozzle 0[.]\d+)$", "", name)
    return LABELS.get(name)


def analyze(fp, name, size, model):
    if not files.valid_name(name) or not name.lower().endswith(SUFFIXES) or not 0 < size <= MAX_BYTES:
        raise ValueError
    fp.seek(0)
    try:
        if name.lower().endswith(".gz"):
            with gzip.GzipFile(fileobj=fp) as source:
                sample = _sample(source)
        else:
            sample = _sample(fp)
    except (EOFError, zlib.error, OSError):
        raise ValueError from None
    values = {}
    for line in sample.splitlines():
        if line.startswith(b";") and len(line) <= 16384 and (m := FIELD.match(line.decode("utf8", "replace"))):
            key = re.sub("[^a-z0-9]+", "_", m[1].lower()).strip("_")
            if key.startswith(("filament_", "estimated_", "paint_", "printer_", "nozzle_diameter", "curr_bed_type", "build_plate_type", "print_time", "model_printing", "time", "total_filament")):
                values[key] = m[2].strip()
    raw = values.get("printer_model") or values.get("printer_settings_id")
    target = _printer(raw) if raw else None
    reason = "model" if raw and (not target or target != model.label) else None
    try:
        paints = _colors(values)
        lengths = _quantities(values, "filament_used_mm")
        meters = sum(lengths)/1000 if lengths else sum(_quantities(values, "filament_used_m")) or None
        total = _quantities(values, "total_filament_used_g")
        grams = files.weight(paints)
        if grams is None and len(total) == 1:
            grams = total[0]
    except (ValueError, RecursionError, TypeError):
        paints, grams, meters, reason = [], None, None, "metadata"
    return dict(name=name, size=size, folder=False, paints=paints, grams=grams, meters=meters,
                _requirements=materials.requirements(values), seconds=_seconds(values), reason=reason, target=target, _image=_picture(sample))
