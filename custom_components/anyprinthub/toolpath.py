"""Bounded visual approximation of material paths. No execution of G-code or macros."""

import base64
import gzip
import math
import re
import struct
import time
import zlib

LIMIT = 32000
WORD = re.compile(rb"([XYZEIJ])([-+]?(?:[0-9]{1,10}(?:\.[0-9]{0,10})?|\.[0-9]{1,10}))")
MOVE = re.compile(rb"^G0?([0123])(?=[XYZEFIJ \t]|$)")


LAYER = re.compile(rb"^;\s*(LAYER_CHANGE|CHANGE_LAYER|LAYER\s*:\s*-?\d+|LAYER NUM/TOTAL_LAYER_COUNT\s*:\s*\d+)\b")


def _paths(stream, animation):
    position = dict.fromkeys(b"XYZE", 0.0)
    relative = extrusion = False
    count, stride, segments = 0, 1, []
    tool, layer, marker, last_z = 0, 0, None, None
    size = 0
    deadline = time.monotonic() + 18

    def add(a, b):
        nonlocal count, stride, layer, last_z
        if a == b:
            return
        if marker is None and (last_z is None or b[2] > last_z + .005):
            layer += 1
            last_z = b[2]
        count += 1
        if count % stride:
            return
        segments.append((*a, *b, layer, tool))
        if len(segments) >= 2 * LIMIT:
            segments[:] = segments[1::2]
            stride *= 2

    for index, raw in enumerate(iter(lambda: stream.readline(65537), b"")):
        if len(raw) > 65536:
            return None
        size += len(raw)
        if size > 256 * 1024**2 or (index % 4096 == 0 and time.monotonic() > deadline):
            return None
        if len(raw) > 1024:
            continue
        line = raw.strip().upper()
        if line.startswith(b";"):
            if match := LAYER.match(line):
                kind = match[1].split(b":")[0].strip()
                if marker is None:
                    # Ignore priming lines before the first slicer layer marker.
                    marker, layer, count, stride = kind, 0, 0, 1
                    segments.clear()
                if marker == kind:
                    layer += 1
            continue
        line = line.partition(b";")[0].strip()
        if line.startswith(b"T") and re.fullmatch(rb"T\d{1,4}", line):
            tool = min(255, int(line[1:]))
            continue
        if not line.startswith((b"G", b"M")):
            continue
        command = line.split(maxsplit=1)[0]
        if command in (b"G90", b"G91"):
            relative = extrusion = command == b"G91"
            continue
        if command in (b"M82", b"M83"):
            extrusion = command == b"M83"
            continue
        if command in (b"G20", b"G18", b"G19"):  # Inches and non-XY arcs need a different projection.
            return None
        move = MOVE.match(line)
        if command != b"G92" and not move:
            continue
        fields = {k[0]: float(v) for k, v in WORD.findall(line)}
        if command == b"G92":
            for k in position:
                if k in fields:
                    position[k] = fields[k]
            continue
        x, y, z, e = position.values()
        for k in position:
            if k in fields:
                offset = extrusion if k == ord("E") else relative
                position[k] = fields[k] + (position[k] if offset else 0)
        nx, ny, nz, ne = position.values()
        if ne <= e or not any(k in fields for k in b"XYIJ"):
            continue
        if max(map(abs, (x, y, z, nx, ny, nz))) > 2048:
            return None
        if move[1] in (b"2", b"3"):
            cx, cy = x + fields.get(ord("I"), 0), y + fields.get(ord("J"), 0)
            radius = math.hypot(x-cx, y-cy)
            if not 0 < radius < 4096:
                return None
            start = math.atan2(y-cy, x-cx)
            direction = 1 if move[1] == b"3" else -1
            sweep = direction * (((math.atan2(ny-cy, nx-cx)-start)*direction) % math.tau or math.tau)
            steps = min(90, max(2, math.ceil(abs(sweep)*radius)))
            prev = (x, y, z)
            if time.monotonic() > deadline:
                return None
            for i in range(1, steps):
                theta = start + i*sweep/steps
                point = (cx + radius*math.cos(theta), cy + radius*math.sin(theta), z+(nz-z)*i/steps)
                add(prev, point)
                prev = point
            add(prev, (nx, ny, nz))
        else:
            add((x, y, z), (nx, ny, nz))
    if len(segments) < 3:
        return None
    if len(segments) > LIMIT:
        segments = segments[::2]
    if animation is not None and 0 < layer <= 65535:
        tags = b"".join(struct.pack("<HB", s[6], s[7]) for s in segments)
        animation.update(tags=base64.b64encode(tags).decode("ascii"), layers=layer, inferred=marker is None)
    packed = b"".join(struct.pack("<6f", *s[:6]) for s in segments)
    return base64.b64encode(packed).decode("ascii")


def preview(fp, name, animation=None):
    """Keep only a small sample of extrusion segments, never the source file."""
    try:
        fp.seek(0)
        if name.lower().endswith(".gz"):
            with gzip.GzipFile(fileobj=fp) as stream:
                return _paths(stream, animation)
        return _paths(fp, animation)
    except (OSError, EOFError, ValueError, zlib.error):
        return None
