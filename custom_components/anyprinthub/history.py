"""Import cloud projects and record observed print outcomes locally."""

import asyncio
from datetime import UTC, datetime
import json
from math import isfinite
import re
import sqlite3

from . import archive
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
        amounts = [_positive(p.get("filament_used_g", p.get("filament_used"))) for p in paints
                   if isinstance(p, dict) and p.get("filament_unit", "g") == "g"]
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


def _item(row, model, observed=None):
    readings = job_readings({k: row.get(k) for k in (
        "gcode_name", "filename", "print_time", "print_status")}, model)
    state = readings.get("job_state")
    result = observed or (state.value if state else None)
    if result not in TERMINAL and result != "active":
        return None
    start, end = _stamp(row.get("start_time")), _stamp(row.get("end_time"))
    stamp = end or start or _stamp(row.get("create_time"))
    item = {"result": result, **_material(row)}
    if stamp:
        item["date"] = datetime.fromtimestamp(stamp, UTC).isoformat()
    if name := readings.get("job_name"):
        item["name"] = name.value
    if duration := readings.get("job_time_elapsed"):
        item["minutes"] = float(duration.value)
    elif start and end and end >= start:
        item["minutes"] = (end - start) / 60
    return item


def _identifier(value):
    return str(value) if re.fullmatch(r"[1-9][0-9]{0,19}", str(value)) else None


def _records(rows, pid, model, current=None):
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or str(row.get("printer_id")) != pid or row.get("delete") in (1, "1"):
            continue
        key = _identifier(row.get("id"))
        if not key or key == current or key in seen:
            continue
        if item := _item(row, model):
            seen.add(key)
            yield row, item


def history_page(rows, pid, model, current=None):
    items = [item for _, item in _records(rows, pid, model, current)]
    return sorted(items, key=lambda x: x.get("date", ""), reverse=True)


class History:
    """One local archive per HA installation, partitioned by account and printer."""

    def __init__(self, runtime):
        self.runtime = runtime
        self.path = archive.database_path(runtime.hass)
        self.scopes = {pid: archive.fingerprint(runtime.entry.data["account"], pid)
                       for pid in runtime.entry.data["printers"]}
        self.lock = asyncio.Lock()
        self.timer = self.importer = self.downloader = self.enricher = None
        self.details = {}
        self.writes = set()
        self.inflight = None
        self.pending = {}
        self.counts = {}
        self.status = "pending"
        self.started = False

    def start(self):
        self.started = True
        self.schedule(10)
        self.capture()

    def schedule(self, seconds):
        if not self.started or self.runtime._closed:
            return
        if self.timer:
            self.timer.cancel()
        self.timer = self.runtime.hass.loop.call_later(seconds, self._launch)

    def _launch(self):
        self.timer = None
        if not self.runtime._closed and (self.importer is None or self.importer.done()):
            self.importer = self.runtime.hass.async_create_background_task(self.sync(), "AnyPrintHub history")

    async def close(self):
        self.started = False
        if self.timer:
            self.timer.cancel()
        tasks = [task for task in (self.importer, self.downloader, self.enricher) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, *self.writes, return_exceptions=True)
        self.pending.clear()
        self.details.clear()

    async def _enrich(self):
        """One low-priority detail at a time. Never block the normal page import."""
        rt = self.runtime
        while self.details and not rt._closed:
            await asyncio.sleep(2)
            if rt._busy or rt._lock.locked() or rt.cloud_status != "connected":
                return
            scope, key = next(iter(self.details))
            row = self.details.pop((scope, key))
            try:
                async with rt._lock:
                    if rt._closed or str(row["printer_id"]) not in rt.available_printers:
                        continue
                    detail = await rt.api.task_detail(row)
                if detail and not rt._closed:
                    await self._db(archive.add_details, scope, key, detail)
            except CloudError as error:
                if error.reason != "cannot_connect":
                    return
            except (OSError, sqlite3.Error, ValueError):
                return

    def _record(self, pid, row, item):
        from .image import allowed_image

        project, task = _identifier(row.get("id")), _identifier(row.get("taskid"))
        task_key = archive.fingerprint("task", task) if task else None
        key = archive.fingerprint("project", project) if project else task_key
        url = row.get("img")
        return (self.scopes[pid], key, task_key, item, url if allowed_image(url) else None)

    def _enqueue(self, records, totals):
        if not records and not totals:
            return
        task = self.runtime.hass.async_create_task(self._save(records, totals))
        self.writes.add(task)
        task.add_done_callback(self.writes.discard)

    def capture(self):
        """Persist cloud observations and totals without blocking the polling loop."""
        if not self.started:
            return
        rt = self.runtime
        records, totals = [], {}
        for pid, scope in self.scopes.items():
            value = rt.values.get(pid, {}).get("print_count")
            n = _positive(value.value) if value else None
            if n is not None and n == int(n) and self.counts.get(pid) != n:
                if pid in self.counts:
                    self.schedule(10)
                totals[scope] = self.counts[pid] = int(n)
            row = rt.jobs.get(pid, {})
            if (str(row.get("printer_id")) != pid or not _identifier(row.get("id"))
                    or str(row["id"]) != rt._tracked.get(pid) or row.get("delete") in (1, "1")):
                continue
            result = rt._last_result.get(pid)
            if result not in TERMINAL and pid not in rt._busy:
                continue
            # A stale active row after a terminal MQTT event must not reset its duration or date.
            if result in TERMINAL and str(row.get("print_status")) not in ("2", "3"):
                continue
            item = _item(row, rt.profile(pid).model.codec, result or "active")
            records.append(self._record(pid, row, item))
        self._enqueue(records, totals)

    def finish(self, pid, task, state):
        """An accepted terminal MQTT report can arrive before the list refresh."""
        if not self.started:
            return
        self.schedule(8)
        rt = self.runtime
        row = rt.jobs.get(pid, {})
        project = rt._tracked.get(pid)
        if not project and not _identifier(task):
            return
        if project and str(row.get("id")) != project:
            row = {"id": project}
        if not project:
            row = {"taskid": task}
        if not _identifier(row.get("id")) and not _identifier(row.get("taskid")):
            return
        item = _item(row, rt.profile(pid).model.codec, state)
        item["date"] = datetime.now(UTC).isoformat(timespec="seconds")
        values = rt.values.get(pid, {})
        if elapsed := values.get("job_time_elapsed"):
            if (minutes := _positive(elapsed.value)) is not None:
                item["minutes"] = minutes
        if name := values.get("job_name"):
            if parsed := job_readings({"gcode_name": name.value}, "").get("job_name"):
                item["name"] = parsed.value
        self._enqueue([self._record(pid, row, item)], {})

    async def _db(self, func, *args):
        async with self.lock:
            return await self.runtime.hass.async_add_executor_job(func, self.path, *args)

    async def _save(self, records, totals):
        try:
            missing = await self._db(archive.save, records, totals)
        except (OSError, sqlite3.Error, ValueError):
            self.status = "storage_error"
            self.counts.clear()
            return False
        if records and any(data["result"] in TERMINAL for _, _, _, data, _ in records):
            self.runtime.rolls.schedule()
        if missing and not self.runtime._closed:
            missing.pop(self.inflight, None)
            self.pending.update(missing)
            if self.downloader is None or self.downloader.done():
                self.downloader = self.runtime.hass.async_create_background_task(
                    self._pictures(), "AnyPrintHub thumbnails")
        return True

    async def _pictures(self):
        from .image import load_picture

        while self.pending and not self.runtime._closed:
            key = next(iter(self.pending))
            url = self.pending.pop(key)
            self.inflight = key
            try:
                picture = await load_picture(self.runtime, url, small=True)
            finally:
                self.inflight = None
            if picture and not self.runtime._closed:
                try:
                    await self._db(archive.store_picture, *key, picture)
                except (OSError, sqlite3.Error):
                    self.status = "storage_error"
                    return
            await asyncio.sleep(0.25)

    async def sync(self):
        """Import all pages on startup and reconcile after a job or missed report."""
        rt = self.runtime
        self.status = "syncing"
        try:
            page, seen = 1, set()
            while not rt._closed:
                async with rt._lock:
                    if rt._closed or rt.cloud_status not in ("connected", "partial"):
                        raise CloudError()
                    rows = await rt.api.project_page(page)
                if rt._closed:
                    return
                records = []
                detail_rows = {}
                for pid in self.scopes:
                    if pid not in rt.available_printers:
                        continue
                    current = rt._tracked.get(pid) if pid in rt._busy and pid not in rt._last_result else None
                    for row, item in _records(rows, pid, rt.profile(pid).model.codec, current):
                        record = self._record(pid, row, item)
                        records.append(record)
                        if (rt.api.profile in ("slicer", "android") and pid in rt._homes
                                and _identifier(row.get("taskid") or row.get("id"))):
                            detail_rows[record[:2]] = {k: row[k] for k in (
                                "printer_id", "id", "taskid", "start_time", "end_time") if k in row}
                if records and not await self._save(records, {}):
                    return
                if detail_rows and not rt._closed:
                    try:
                        missing = await self._db(archive.missing_details, list(detail_rows))
                    except (OSError, sqlite3.Error):
                        missing = []
                    for key in missing:
                        if len(self.details) >= 100:
                            break
                        self.details[key] = detail_rows[key]
                    if self.details and not rt._closed and (not self.enricher or self.enricher.done()):
                        self.enricher = rt.hass.async_create_background_task(self._enrich(), "AnyPrintHub details")
                if len(rows) < 50:
                    self.status = "ready"
                    return
                signature = tuple(str(r.get("id")) for r in rows if isinstance(r, dict))
                if signature in seen:
                    raise CloudError()
                seen.add(signature)
                page += 1
                await asyncio.sleep(1)
        except CloudError:
            self.status = "offline"
        finally:
            self.schedule(900)

    async def statistics(self, pid):
        from homeassistant.util import dt as dt_util

        try:
            return await self._db(archive.statistics, self.scopes[pid], dt_util.now().tzinfo)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            raise CloudError() from None

    async def read(self, pid, page):
        try:
            data = await self._db(archive.page, self.scopes[pid], page)
        except (OSError, sqlite3.Error, ValueError):
            raise CloudError() from None
        data["sync"] = self.status
        return data
