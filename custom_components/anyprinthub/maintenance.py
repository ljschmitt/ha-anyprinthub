"""Operator-initiated maintenance. No background installation or automatic retry."""
import os
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from . import archive, guide
from .capabilities import detect
from .snapshot import DRYING_KEYS
from .telemetry import ACTIVE, PREPARATION, readings


def database_check(path):
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            return (db.execute("PRAGMA quick_check(1)").fetchone() == ("ok",)
                    and db.execute("SELECT COUNT(*) FROM prints").fetchone() is not None)
    except sqlite3.Error:
        return False


def newer(current, target):
    def parts(value):
        return tuple(map(int, value.lstrip("vV").split(".")))
    if not guide.version(current) or not guide.version(target) or "-" in current + target:
        return False
    old, new = parts(current), parts(target)
    return len(old) == len(new) and new > old


def installation(path, scope, order=None):
    """Write ahead of the only possible send. Never store approval credentials."""
    with archive._database(path) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS ota_guard(
            scope TEXT PRIMARY KEY, unit TEXT, target TEXT, expires INTEGER)""")
        db.execute("DELETE FROM ota_guard WHERE expires <= ?", (time.time(),))
        if order:
            db.execute("INSERT OR REPLACE INTO ota_guard VALUES (?,?,?,?)", (scope, *order))
        return db.execute("SELECT unit,target,expires FROM ota_guard WHERE scope=?", (scope,)).fetchone()


class Firmware:
    def __init__(self, runtime):
        self.rt = runtime
        self.offers = {}
        self.pending = {}
        self.native = {}
        self.restored = set()
        self.storage_ok = True
        self.outcome = {}

    async def restore(self):
        try:
            for pid, scope in self.rt.history.scopes.items():
                row = await self.rt.history._db(installation, scope)
                if row:
                    unit, target, expires = row
                    self.pending[pid] = unit, target, time.monotonic() + min(1800, expires - time.time())
                    self.restored.add(pid)
        except (OSError, sqlite3.Error):
            self.storage_ok = False

    def arm(self, pid, unit, ticket, user, authorized):
        offer = self.offers.get(pid)
        if (not offer or offer[:3] != (ticket, user, self.check(pid, unit, authorized))
                or time.monotonic() >= offer[3]):
            raise ValueError
        self.native[pid] = (unit, user, ticket)

    def locked(self, pid):
        versions = self.rt._homes.get(pid, {}).get("firmware", {})
        pending = self.pending.get(pid)
        if pending:
            unit, target, deadline = pending
            report = getattr(self.rt.current(pid).get("wb_ota_" + unit), "value", None)
            verified = versions.get(unit, {}).get("current") == target or report == "version:" + target
            if time.monotonic() < deadline and not verified:
                return True
            self.pending.pop(pid, None)
            self.restored.discard(pid)
            self.outcome[pid] = "verified" if verified else "unconfirmed"
        return any(str(getattr(r, "value", "")).split(":")[0] in ("download", "install")
                   for k, r in self.rt.current(pid).items() if k.startswith("wb_ota_"))

    def check(self, pid, unit, authorized):
        rt = self.rt
        profile = rt.profile(pid)
        model = profile.model
        values = rt.current(pid)
        def value(key):
            return getattr(values.get(key), "value", None)
        route = rt._routes.get(pid, {})
        if (not self.storage_ok or not authorized() or rt._closed or rt.api.profile != "slicer" or rt._issue(pid, values)
                or rt.entry.data.get("token") != rt.api.token or rt.cloud_status != "connected"
                or not rt.printer_traffic(pid)["mqtt_subscribed"] or not route.get("key")
                or not model.label or not model.number or model.observation_only or model.conflict
                or self.locked(pid) or pid not in rt._cloud_idle or pid in rt._busy
                or value("printer_online") != "on" or value("work_state") != "free"
                or value("job_state") in ACTIVE | {"paused"} or value("job_phase") in PREPARATION
                or value("wb_calibration") == "running" or value("wb_extruder") in ("heating","switching","extruding")
                or pid in rt._ace_finish or pid in rt._ace_pending or pid in rt._hardware_pending
                or pid in rt.files.pending or rt.files.cooldown.get(pid, 0) > time.monotonic()
                or rt._pending_commands.get(pid, 0) > time.monotonic()):
            raise ValueError
        devices = rt.snapshot(pid)[1].get("workbench", {}).get("firmware", {})
        boxes = {i for i, _ in profile.boxes if i in (0, 1)} | {i for i in (0, 1) if "ace" + str(i) in devices}
        if unit != "printer" and unit not in {"ace" + str(i) for i, identity in profile.boxes if identity and i in (0, 1)}:
            raise ValueError
        for i, key in enumerate(DRYING_KEYS):
            dry = getattr(values.get(key), "active", None)
            if dry or (i in boxes and (dry is not False or not rt._ace_idle.get((pid, i)))):
                raise ValueError
        item = devices.get(unit, {})
        if (item.get("needed") is not True or not newer(item.get("current"), item.get("target"))
                or any(x.get("stage") in ("download", "install") for x in devices.values())):
            raise ValueError
        return (unit, item["current"], item["target"], route["key"], model.number, tuple(sorted(boxes)))

    async def request(self, pid, unit, user, authorized, ticket=None):
        rt = self.rt
        if rt._lock.locked():
            raise ValueError
        async with rt._lock:
            before = self.check(pid, unit, authorized)
            if ticket is None:
                nonce = secrets.token_hex(16)
                self.offers[pid] = (nonce, user, before, time.monotonic() + 60)
                return dict(revision=nonce, current=before[1], target=before[2], unit=unit)
            offer = self.offers.pop(pid, None)
            if not offer or offer[:3] != (ticket, user, before) or offer[3] <= time.monotonic():
                raise ValueError
            # Explicitly re-read the cloud list and detail. Never retry a write on session expiry.
            await rt.api.identify(rt.entry.data["account"])
            row = (await rt.api.printers()).get(pid, {})
            if (str(row.get("device_status")) != "1" or str(row.get("is_printing")) != "1"
                    or row.get("key") != before[3] or str(row.get("machine_type")) != str(before[4])):
                raise ValueError
            raw = await rt.api.info(pid)
            profile = rt.profile(pid)
            refreshed = detect(row, raw, profile)
            if (refreshed.model.conflict or refreshed.model.label != profile.model.label
                    or refreshed.boxes != profile.boxes
                    or str(raw.get("device_status", 1)) != "1" or str(raw.get("is_printing", 1)) != "1"):
                raise ValueError
            if unit != "printer":
                boxes = raw.get("multi_color_box_version")
                if not isinstance(boxes, list) or sum(isinstance(b, dict) and str(b.get("box_id")) == unit[-1]
                                                      for b in boxes) != 1:
                    raise ValueError
            versions = guide.firmware(raw)
            item = versions.get(unit, {})
            if (item.get("needed") is not True or (item.get("current"), item.get("target")) != before[1:3]
                    or any("ace"+str(i) in versions and i not in before[5] for i in (0, 1))):
                raise ValueError
            fresh = readings(raw, rt.profile(pid).model.codec)
            for i, key in enumerate(DRYING_KEYS):
                active = getattr(fresh.get(key), "active", None)
                if active or (i in before[5] and active is not False):
                    raise ValueError
            if self.check(pid, unit, authorized) != before or offer[3] <= time.monotonic():
                raise ValueError
            # A timeout can mean the order was accepted. Block double submissions in either case.
            try:
                await rt.history._db(installation, rt.history.scopes[pid], (unit, before[2], time.time() + 1800))
            except (OSError, sqlite3.Error):
                raise ValueError from None
            if self.check(pid, unit, authorized) != before or offer[3] <= time.monotonic():
                raise ValueError
            self.outcome.pop(pid, None)
            self.pending[pid] = (unit, before[2], time.monotonic() + 1800)
            rt._confirm(pid)
            await rt.api.install_firmware(pid, *before[:3])
            return {"accepted": True}


def _health(path, scope, snapshot=None):
    """One bounded row per hour and account. Never retain topics or payloads."""
    hour = int(time.time() // 3600)
    with archive._database(path) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS uptime(
            scope TEXT, hour INTEGER, seconds REAL, cloud REAL, mqtt REAL, expected REAL,
            drops INTEGER, reconnects INTEGER, cpu REAL, ram REAL, PRIMARY KEY(scope,hour))""")
        if snapshot:
            db.execute("DELETE FROM uptime WHERE hour<=?", (hour - 720,))
            db.execute("""INSERT INTO uptime VALUES (?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(scope,hour) DO UPDATE SET seconds=seconds+excluded.seconds,
                cloud=cloud+excluded.cloud, mqtt=mqtt+excluded.mqtt, expected=expected+excluded.expected,
                drops=drops+excluded.drops, reconnects=reconnects+excluded.reconnects,
                cpu=cpu+excluded.cpu, ram=max(ram, excluded.ram)""", (scope, hour, *snapshot))
            return
        return db.execute("""SELECT hour, seconds, cloud, mqtt, expected, drops, reconnects, cpu, ram
                             FROM uptime WHERE scope=? AND hour>? ORDER BY hour""", (scope, hour - 720)).fetchall()


def _rss():
    try:
        return round(int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") / 1048576, 1)
    except (OSError, ValueError, IndexError, AttributeError):
        return 0


class Health:
    """Observe existing transitions. CPU and resident memory describe the entire Core process."""
    def __init__(self, rt):
        self.rt = rt
        self.scope = archive.fingerprint(rt.entry.data["account"], "health")
        self.last = None
        self.lost = False
        self.totals = [0] * 8

    def observe(self):
        now = time.monotonic()
        cpu = time.process_time()
        status = self.rt.mqtt_status
        if self.last:
            start, prev_cpu, cloud, mqtt = self.last
            elapsed = max(0, now - start)
            self.totals[0] += elapsed
            self.totals[1] += elapsed * (cloud == "connected")
            self.totals[2] += elapsed * (mqtt == "ready")
            self.totals[3] += elapsed * (mqtt not in ("idle", "disabled"))
            self.totals[6] += max(0, cpu - prev_cpu)
            if status in ("idle", "disabled"):
                self.lost = False
            elif mqtt == "ready" and status != "ready":
                self.totals[4] += 1
                self.lost = True
            elif status == "ready" and self.lost:
                self.totals[5] += 1
                self.lost = False
        self.last = now, cpu, self.rt.cloud_status, status

    async def flush(self, now=None):
        if not self.last:
            return
        self.observe()
        snapshot, self.totals = self.totals, [0] * 8
        snapshot[7] = await self.rt.hass.async_add_executor_job(_rss)
        try:
            await self.rt.history._db(_health, self.scope, snapshot)
        except (sqlite3.Error, OSError):
            for i, value in enumerate(snapshot[:7]):
                self.totals[i] += value

    async def summary(self):
        self.observe()
        try:
            rows = await self.rt.history._db(_health, self.scope)
        except (sqlite3.Error, OSError):
            raise ValueError from None
        recent = self.totals.copy()
        recent[7] = await self.rt.hass.async_add_executor_job(_rss)
        hour = int(time.time() // 3600)
        rows.append((hour, *recent))
        def aggregate(hours):
            sample = [r[1:] for r in rows if r[0] > hour - hours]
            seconds, cloud, mqtt, expected, drops, reconnects, cpu, _ = map(sum, zip(*sample))
            def pct(n, d):
                return round(100 * n / d, 2) if d else None
            return dict(seconds=int(seconds), cloud=pct(cloud, seconds), mqtt=pct(mqtt, expected),
                        drops=drops, reconnects=reconnects, cpu=pct(cpu, seconds),
                        ram=max(r[-1] for r in sample) or None)
        return {str(d): aggregate(24 * d) for d in (1, 7, 30)}
