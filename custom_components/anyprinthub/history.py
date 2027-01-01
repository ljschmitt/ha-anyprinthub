"""Read-only, per-printer projection of the account project list."""

from datetime import UTC, datetime
import json
from math import isfinite
import re
import time

from .cloud import CloudError
from .telemetry import TERMINAL, job_readings


def _positive(value):
    if type(value) not in (int, float, str):
        return None
    try:
        n = float(value)
        if isfinite(n) and 0 <= n < 10**8:
            return round(n, 3)
    except (ValueError, OverflowError):
        pass
    return None


def _material(row):
    """Distinguish reported quantities from slicer estimates. Never guess a unit."""
    raw, unit = row.get("material"), row.get("material_unit")
    if isinstance(raw, str) and (m := re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(kg|g|mm|m|ml|mL|L)\s*", raw)):
        raw, unit = m.groups()
    if unit in ("kg", "g", "mm", "m", "ml", "mL", "L") and (amount := _positive(raw)) is not None:
        return {"amount": amount, "unit": unit, "estimated": False}
    sliced = row.get("slice_param")
    if isinstance(sliced, str) and len(sliced) <= 65536:
        try:
            sliced = json.loads(sliced)
        except (ValueError, RecursionError):
            return {}
    paints = sliced.get("paint_infos") if isinstance(sliced, dict) else None
    if isinstance(paints, list) and 0 < len(paints) <= 32:
        amounts = [_positive(p.get("filament_used")) for p in paints if isinstance(p, dict)]
        if len(amounts) == len(paints) and None not in amounts:
            return {"amount": round(sum(amounts), 2), "unit": "g", "estimated": True}
    return {}


def _stamp(value):
    if type(value) in (str, int) and re.fullmatch(r"\d{10}(?:\d{3})?", str(value)):
        stamp = int(value)
        if stamp >= 10**12:
            stamp //= 1000
        if 946684800 <= stamp < 4102444800:
            return stamp
    return None


def history_page(rows, pid, model, current=None):
    """IDs and signed image URLs are private. Only completed jobs reach the browser."""
    items, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or str(row.get("printer_id")) != pid or row.get("delete") in (1, "1"):
            continue
        key = str(row.get("id"))
        if not re.fullmatch(r"[1-9]\d{0,19}", key) or key == current or key in seen:
            continue
        readings = job_readings({k: row.get(k) for k in (
            "gcode_name", "filename", "print_time", "print_status")}, model)
        state = readings.get("job_state")
        if not state or state.value not in TERMINAL:
            continue
        seen.add(key)
        start, end = _stamp(row.get("start_time")), _stamp(row.get("end_time"))
        stamp = end or start or _stamp(row.get("create_time"))
        item = {"result": state.value, **_material(row)}
        if stamp:
            item["date"] = datetime.fromtimestamp(stamp, UTC).isoformat()
        if name := readings.get("job_name"):
            item["name"] = name.value
        if duration := readings.get("job_time_elapsed"):
            item["minutes"] = float(duration.value)
        elif start and end and end >= start:
            item["minutes"] = (end - start) / 60
        items.append(item)
    return sorted(items, key=lambda x: x.get("date", ""), reverse=True)


async def recent_jobs(runtime, pid, page):
    """Cache only sanitized data, sharing one request per page across selected devices."""
    async with runtime._lock:
        if (runtime._closed or pid not in runtime.available_printers
                or runtime.cloud_status not in ("connected", "partial")):
            raise CloudError()
        cached = runtime.history.get(page)
        if cached and time.monotonic() < cached[0]:
            return cached[1].get(pid, {"jobs": [], "more": False})
        rows = await runtime.api.project_page(page)
        if runtime._closed:
            raise CloudError()
        result = {}
        for selected in runtime.entry.data["printers"]:
            current = runtime._tracked.get(selected) if selected in runtime._busy else None
            result[selected] = {
                "jobs": history_page(rows, selected, runtime.profile(selected).model.codec, current),
                "more": len(rows) >= 50 and page < 5,
            }
        runtime.history[page] = (time.monotonic() + 60, result)
        return result[pid]
