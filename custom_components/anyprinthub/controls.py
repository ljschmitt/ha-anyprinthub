"""On-demand printer preferences. A status read never initiates a settings change."""
import asyncio
import time
from uuid import uuid4

from . import cooldowns, guide, hardware, materials, spools
from .models import KOBRA_X
from .parts import require
from .workbench import flag, number, obj, volume

ASSIST = {name: index for index, name in enumerate(guide.OPTIONS) if name != "refill"}
AI = {"foreign", "spaghetti", "foreign_level", "spaghetti_level", "pause"}


def enrich(home, detail, row):
    home["queue"] = home.get("queue") is True or flag(detail.get("is_queue_task", row.get("is_queue_task"))) is True
    if "flush_volume" in detail:
        value = volume(detail["flush_volume"])
        home["flush"] = value if home.get("flush", value) == value else None


def supplement(job, home):
    project = home.get("_project", {})
    task = str(job.get("taskid") or job.get("id", ""))
    if not hardware.identifier(task) or str(project.get("taskid") or project.get("id")) != task:
        return
    for key in ("estimate_seconds", "estimate", "flush_volume"):
        if key in project:
            job.setdefault(key, project[key])


def queue_view(data, pid):
    rows = obj(data).get("list")
    require(isinstance(rows, list) and str(data.get("printer_id", pid)) == pid)
    items = []
    for row in rows[:50]:
        require(isinstance(row, dict) and str(row.get("printer_id", pid)) == pid)
        name = row.get("name")
        item = {}
        if (isinstance(name, str) and name.isprintable() and len(name) <= 160
                and not any(c in name for c in "/\\?#<>:")):
            item["name"] = name
        for key, maximum in (("print_status", 99), ("progress", 100), ("remain_time", 129600)):
            if (value := number(row.get(key), maximum)) is not None:
                item[key] = value
        items.append(item)
    return {"items": items, "more": len(rows) > 50}


def ai_view(data):
    """Future bits or extensions keep known flags readable but prevent whole-record writes."""
    mask = obj(data).get("status")
    require(type(mask) is int and mask >= 0)
    result = {"spaghetti": bool(mask & 1), "foreign": bool(mask & 2)}
    levels, notice = data.get("sensitivity_level"), data.get("notice_type")
    valid = not (mask & ~3) and not data.keys() - {"status", "type", "count", "sensitivity_level", "notice_type"}
    for row in (levels, notice):
        if not isinstance(row, list) or not 2 <= len(row) <= 3 or any(
                type(n) is not int or n not in (0, 1, 2) for n in row):
            return result, False
        if row[2:] and row[2]:
            valid = False
    if result["spaghetti"]:
        result["spaghetti_level"] = levels[1]
        if notice[1] in (1, 2):
            result["pause"] = notice[1] == 1
        else:
            valid = False
    if result["foreign"]:
        result["foreign_level"] = levels[0]
    return result, valid and notice[0] == 0


def command(group, values, field, value):
    """Only accept one deliberate edit to an existing, verified setting."""
    require(field in values and type(value) is type(values[field]) and value != values[field])
    if group == "assist":
        require(field in ASSIST and type(value) is bool)
        return 1253, {"assistant_settings": [{"option": ASSIST[field], "value": int(value)}]}
    if group == "flush":
        require(field == "flush" and type(value) is int and 0 <= value <= 600 and value % 10 == 0)
        return 1254, {"flush_volume": value}
    require(group == "ai" and field in AI and value in (0, 1, 2))
    settings = {**values, field: value}
    spag, foreign = settings["spaghetti"], settings["foreign"]
    mask = int(spag) + 2 * int(foreign)
    # Newly enabled detectors start at medium sensitivity with pause for spaghetti.
    return 1243, {"ai_settings": {
        "status": mask, "type": 2 if mask else 1, "count": 60 if mask else 1,
        "sensitivity_level": [settings.get("foreign_level", 1) if foreign else 0,
                              settings.get("spaghetti_level", 1) if spag else 0, 0],
        "notice_type": [0, (1 if settings.get("pause", True) else 2) if spag else 0, 0],
    }}


class Preferences:
    def __init__(self, runtime):
        self.rt = runtime
        self.pending = {}
        self.views = {}
        self.next_query = {}

    def reset(self):
        for future in self.pending.values():
            if not future.done():
                future.set_result(None)
        self.pending.clear()
        self.views.clear()

    def receive(self, pid, data):
        future = self.pending.get(pid)
        if future and not future.done() and isinstance(data, dict):
            future.set_result(data)

    def summary(self, pid):
        rt = self.rt
        home = rt._homes.get(pid, {})
        if rt.api.profile != "slicer" or not home or home.get("legacy_only"):
            return {}
        result = {}
        if home.get("queue"):
            result["queue"] = True
        if rt.profile(pid).model.technology != "fdm":
            return result
        if profiles := home.get("_slots"):
            result["slot_profiles"] = {f"{box}/{slot}": {k: item[k] for k in ("color", "colors", "icon", "material")}
                                       for (box, slot), item in profiles.items()}
        if "fod_support" in home.get("features", []):
            result["ai_available"] = True
        if ASSIST.keys() & home.get("_assist", (0, {}))[1].keys():
            result["assist_available"] = True
        job = rt.jobs.get(pid, {}) if pid in rt._busy else {}
        value = volume(job.get("flush_volume", home.get("flush")))
        if value is not None:
            result["flush"] = value
        return result

    def context(self, pid, group, authorized):
        rt = self.rt
        model, route = rt.profile(pid).model, rt._routes.get(pid, {})
        current, home = rt.current(pid), rt._homes.get(pid, {})
        summary = self.summary(pid)
        require(authorized() and not rt._closed and rt.cloud_status == "connected"
                and rt.api.token == rt.entry.data.get("token") and hardware.identifier(pid)
                and model.label and not model.conflict and not model.observation_only and route.get("key")
                and getattr(current.get("printer_online"), "value", None) == "on"
                and cooldowns(rt.hass).get(rt.entry.entry_id, 0) <= time.monotonic())
        if group == "queue":
            require(summary.get("queue"))
            return route["key"], model
        if group == "slot":
            require(summary.get("slot_profiles"))
        else:
            require(group in ("ai", "assist", "flush")
                    and ("flush" in summary if group == "flush" else summary.get(group + "_available")))
        if group == "ai":
            require(rt.mqtt_status == "ready" and rt.broker and pid in rt.broker.routes.values())
        firmware = home.get("firmware", {}).get("printer", {}).get("current")
        busy = pid in rt._busy
        task = rt.jobs.get(pid, {}) if busy else {}
        state = getattr(current.get("job_state"), "value", None)
        option = "allow_material_profiles" if group == "slot" else "allow_preferences"
        ready = bool(rt.entry.options.get(option) is True and rt.mqtt_enabled
                     and rt.mqtt_status == "ready" and rt.broker and pid in rt.broker.routes.values()
                     and firmware and rt._pending_commands.get(pid, 0) <= time.monotonic()
                     and not any(k.startswith("wb_ota_") and v.value not in ("done", "version:" + firmware)
                                 for k, v in current.items() if not k.startswith("wb_ota_ace"))
                     and getattr(current.get("wb_calibration"), "value", None) != "running"
                     and getattr(current.get("wb_extruder"), "value", None) not in ("heating", "switching", "extruding")
                     and ((not busy and pid in rt._cloud_idle and state in (None, "idle", "finished", "cancelled", "failed")
                           and getattr(current.get("work_state"), "value", None) == "free")
                          or (group == "flush" and busy and state == "printing" and rt.hardware_view(pid).get("printing")
                              and hardware.identifier(str(task.get("id"))))))
        return route["key"], model, firmware, rt._broker_generation, task.get("id"), task.get("taskid"), ready

    async def read(self, pid, group, valid):
        rt = self.rt
        if group == "ai":
            # The cloud suppresses duplicate queries within three seconds.
            delay = self.next_query.get(pid, 0) - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            require(valid())
            future = self.pending[pid] = asyncio.get_running_loop().create_future()
            try:
                self.next_query[pid] = time.monotonic() + 3.2
                await rt.api.preference(pid, 1242)
                return ai_view(await asyncio.wait_for(future, 8))
            finally:
                self.pending.pop(pid, None)
        if group == "flush":
            value = self.summary(pid)["flush"]
            return {"flush": value}, value % 10 == 0
        flags = rt._homes[pid]["_assist"][1]
        values = {k: v for k, v in flags.items() if k in ASSIST and type(v) is bool}
        require(values)
        current = rt.current(pid)
        consistent = all(getattr(current.get("wb_assist_" + k), "value", None)
                         in (None, "on" if v else "off") for k, v in values.items())
        return values, consistent

    async def refresh(self, pid, group):
        if group == "assist":
            self.rt._homes[pid].pop("_assist", None)
        self.rt._confirm(pid)
        await self.rt._sync_account()

    def slot_snapshot(self, pid, box, slot):
        rt = self.rt
        require(type(slot) is int and slot in range(1, 5) and type(box) is int and box in (-1, 0, 1))
        require(box != -1 or rt.profile(pid).model.codec == KOBRA_X)
        key = (spools.RACK, spools.PRIMARY, spools.SECONDARY)[box + 1]
        groups = spools.inventory(rt.current(pid))
        group = groups.get(key)
        require(group and group["box_id"] == box and group["source"] in ("internal", "ace"))
        item = group["spool_info"][slot - 1]
        require(item["spool_loaded"] and not item["reserved_by_ace"])
        profile = rt._homes.get(pid, {}).get("_slots", {}).get((box, slot))
        require(profile and profile["material"] == item["material_type"] and profile["color"] == item["color"])
        safe = (profile["editable"] and item["editable"] and (box == -1 or group.get("connected") is True)
                and rt.profile(pid).model.codec == KOBRA_X and rt._ace_cloud.get(pid) == groups
                and not rt._ace_pending.get(pid) and not rt._ace_finish.get(pid)
                and not rt._hardware_pending.get(pid) and rt.files.ready(pid))
        return profile, item["display_slot"], groups, safe

    async def slot_request(self, pid, msg, before, valid):
        rt = self.rt
        box, slot = msg["box"], msg["slot"]
        previous = self.views.pop(pid, None)
        current = self.slot_snapshot(pid, box, slot)
        profile, display, _, safe = current
        if msg["action"] == "read":
            result = {"values": profile, "profiles": materials.PROFILES}
            if safe and before[-1]:
                revision = uuid4().hex
                self.views[pid] = revision, "slot", before, time.monotonic() + 90, (box, slot, current)
                result["revision"] = revision
            else:
                result["reason"] = ("readonly" if not safe else "locked"
                                    if not rt.entry.options.get("allow_material_profiles") else "busy")
            model = rt.profile(pid).model
            values = rt.current(pid)
            if (model.codec == KOBRA_X and materials.diameter(getattr(values.get("nozzle_diameter"), "value", None)) == 0.4
                    and getattr(values.get("nozzle_material"), "value", None) == "hardened_steel"):
                result["reference"] = materials.REFERENCE
            result["roll"] = await rt.rolls.summary(pid, display)
            require(valid() and current == self.slot_snapshot(pid, box, slot))
            return result
        require(msg.get("confirmed") is True and previous and safe and before[-1]
                and previous[:3] == (msg.get("revision"), "slot", before)
                and previous[3] > time.monotonic() and previous[4] == (box, slot, current))
        requested = msg["profile"]
        payload = materials.selection(box, slot, requested)
        require(any(profile[k] != v for k, v in requested.items()))
        await self.refresh(pid, "slot")
        require(valid() and current == self.slot_snapshot(pid, box, slot) and previous[3] > time.monotonic())
        rt._confirm(pid)
        await rt.api.set_slot_profile(pid, payload)
        await self.refresh(pid, "slot")
        require(valid())
        actual, number, _, _ = self.slot_snapshot(pid, box, slot)
        return {"verified": display == number and all(actual[k] == v for k, v in requested.items())}

    async def request(self, pid, authorized, msg):
        rt, group = self.rt, msg["group"]
        require(not rt._lock.locked() and not rt.firmware.locked(pid))
        async with rt._lock:
            before = self.context(pid, group, authorized)

            def valid():
                return self.context(pid, group, authorized) == before

            if group == "slot":
                return await self.slot_request(pid, msg, before, valid)
            if group == "queue":
                require(msg["action"] == "read")
                result = queue_view(await rt.api.queue(pid), pid)
                require(valid())
                return result
            previous = self.views.pop(pid, None)
            writing = msg["action"] == "apply"
            if writing:
                require(before[-1] and previous and previous[:3] == (msg.get("revision"), group, before)
                        and previous[3] > time.monotonic() and msg.get("confirmed") is True)
            if writing or group != "ai":
                await self.refresh(pid, group)
                require(valid())
            values, safe = await self.read(pid, group, valid)
            require(valid())
            if not writing:
                result = {"values": values}
                if safe and before[-1]:
                    token = uuid4().hex
                    self.views[pid] = token, group, before, time.monotonic() + 90, values
                    result["revision"] = token
                else:
                    result["reason"] = ("extended" if not safe else "locked"
                                        if not rt.entry.options.get("allow_preferences") else "busy")
                return result
            require(safe and previous[4] == values and previous[3] > time.monotonic())
            field, value = msg["field"], msg["value"]
            order, data = command(group, values, field, value)
            if group == "flush" and pid in rt._busy:
                job = (await rt.api.projects({pid})).get(pid, {})
                require(str(job.get("printer_id")) == pid and job.get("id") == before[4]
                        and job.get("taskid") == before[5] and str(job.get("print_status")) == "1"
                        and str(job.get("pause")) == "0" and str(job.get("delete", 0)) == "0"
                        and volume(job.get("flush_volume", values["flush"])) == values["flush"])
            require(valid() and previous[3] > time.monotonic())
            # Never repeat a write, even on an ambiguous transport failure.
            rt._confirm(pid)
            await rt.api.preference(pid, order, data)
            if group != "ai":
                await self.refresh(pid, group)
            require(valid())
            actual, consistent = await self.read(pid, group, valid)
            expected = ai_view(data["ai_settings"])[0] if group == "ai" else {**values, field: value}
            return {"verified": valid() and consistent and actual == expected}
