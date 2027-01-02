"""Operator-initiated maintenance. No background installation or automatic retry."""
import secrets
import sqlite3
import time
from contextlib import closing

from . import guide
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


class Firmware:
    def __init__(self, runtime):
        self.rt = runtime
        self.offers = {}
        self.pending = {}

    def locked(self, pid):
        versions = self.rt._homes.get(pid, {}).get("firmware", {})
        pending = self.pending.get(pid)
        if pending:
            unit, target, deadline = pending
            if time.monotonic() < deadline and versions.get(unit, {}).get("current") != target:
                return True
            self.pending.pop(pid, None)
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
        if (not authorized() or rt._closed or rt.api.profile != "slicer" or rt._issue(pid, values)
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
            self.pending[pid] = (unit, before[2], time.monotonic() + 1800)
            rt._confirm(pid)
            await rt.api.install_firmware(pid, *before[:3])
            return {"accepted": True}
