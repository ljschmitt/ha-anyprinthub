"""Local, account-scoped spool inventory and idempotent usage journal."""

import asyncio
import json
import math
import re
import secrets
import sqlite3
import time

from . import archive, files, materials, spools

ACTIONS = ("list", "stock", "create", "edit", "assign", "detach", "consume", "archive", "restore")
MAX_ROLLS = 500


def amount(value, limit=100000):
    if type(value) not in (int, float) or not 0 <= value <= limit or not math.isfinite(value):
        raise ValueError
    return round(value, 3)


def slot_data(values):
    """Use physical bay, not the display number that shifts when an ACE is attached."""
    result = {}
    for group in spools.inventory(values).values():
        for slot in group["spool_info"]:
            if slot["reserved_by_ace"] or slot["spool_loaded"] is None:
                continue
            index = slot["local_slot"] - 1
            box = slot["box_id"]
            raw = values.get(f"spool:{box}:{index}")
            result[slot["display_slot"]] = {
                "bay": f"{slot['source']}/{box}/{index}", "slot": slot["display_slot"],
                "source": slot["source"], "loaded": slot["spool_loaded"], "wire": slot["ams_index"],
                "box": box, "local_slot": slot["local_slot"],
                "material": slot["material_type"], "color": slot["color"],
                "tag": getattr(raw, "tag", None), "fed": slot["fed"] or slot["source"] == "external",
            }
    return result


def same(roll, slot):
    # Keep physical evidence independent of editable local inventory labels.
    return (slot["loaded"] and slot["material"] and roll.get("reported_material", roll["material"]) == slot["material"]
            and roll.get("reported_color", roll["color"]) == slot["color"] and roll.get("tag") == slot["tag"])


def bind(roll, scope, slot):
    roll.update(scope=scope, bay=slot["bay"], tag=slot["tag"],
                reported_material=slot["material"], reported_color=slot["color"])


def unbind(roll):
    roll.update(scope=None, bay=None)


def locate(rolls, scope, slot):
    return next((rid for rid, r in rolls.items()
                 if r["scope"] == scope and r["bay"] == slot["bay"] and same(r, slot)), None)


def reconcile(rolls, machines, review=None):
    if review is None:
        review = {}
    tags = {}
    for scope, machine in machines.items():
        for s in machine["slots"].values():
            if s["tag"]:
                tags.setdefault(s["tag"], []).append((scope, s))
    for rid, roll in rolls.items():
        scope = roll["scope"]
        if scope in machines:
            slot = next((s for s in machines[scope]["slots"].values() if s["bay"] == roll["bay"]), None)
            if slot and not same(roll, slot):
                review.setdefault(scope, {})[slot["bay"]] = rid
                unbind(roll)
        if not roll.get("tag") or roll["archived"]:
            continue
        hits = tags.get(roll["tag"], [])
        if len(hits) > 1:
            unbind(roll)
        elif hits and same(roll, hits[0][1]):
            bind(roll, *hits[0])
        if roll["scope"]:
            review.get(roll["scope"], {}).pop(roll["bay"], None)


def replacement(rolls, scope, slots, target, required, excluded):
    """Prefer a color match, then an installed spool and the smallest sufficient balance."""
    if not target or not target["material"] or not required:
        return None
    local = {s["bay"]: s for s in slots.values()}
    candidates = []
    for rid, roll in rolls.items():
        if (rid in excluded or roll["archived"] or roll["material"] != target["material"]
                or roll["remaining"] < required or roll["scope"] not in (None, scope)):
            continue
        slot = None
        if roll["scope"] is not None:
            current = local.get(roll["bay"])
            if (not current or not same(roll, current) or current["source"] == "external"
                    or current["material"] != target["material"]):
                continue
            slot = current["slot"]
        match = bool(roll["color"] and roll["color"] == target["color"])
        candidates.append((not match, slot is None, roll["remaining"], rid, slot))
    if not candidates:
        return None
    different, _, remaining, rid, slot = min(candidates)
    roll = rolls[rid]
    return {"id": rid, "name": roll["name"], "remaining": remaining, "slot": slot,
            "color": roll["color"], "same_color": not different, "estimated": roll["estimated"]}


def label(text):
    if (not isinstance(text, str) or not 1 <= len(text.strip()) <= 48
            or not text.isprintable()):
        raise ValueError
    return text.strip()


def profile(rolls, rid, msg):
    """Keep the internal journal key stable, even when a label changes."""
    roll = rolls[rid]
    for key in ("manufacturer", "product", "code", "material"):
        if key in msg:
            roll[key] = label(msg[key]) if msg[key] or key == "material" else None
    code = roll.get("code")
    if code and (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}", code)
                 or any(code.lower() in (key, (other.get("code") or "").lower())
                        for key, other in rolls.items() if key != rid)):
        raise ValueError
    if "color" in msg:
        color = msg["color"]
        if (not isinstance(color, list) or len(color) != 3
                or any(type(c) is not int or not 0 <= c <= 255 for c in color)):
            raise ValueError
        roll["color"] = color
    if "diameter" in msg:
        diameter = amount(msg["diameter"], 4)
        if diameter < 1:
            raise ValueError
        roll["diameter"] = diameter
    if "tare" in msg:
        roll["tare"] = None if msg["tare"] is None else amount(msg["tare"], 10000)


def record(db, account, event, date, entries, rolls, estimated):
    # A project may use the same spool for multiple paint indices.
    for rid, grams in entries.items():
        roll = rolls[rid]
        price = roll["price"]
        grams = amount(grams)
        if not grams:
            continue
        cost = None if price is None else round(price * grams / 1000, 6)
        cursor = db.execute("INSERT OR IGNORE INTO spool_usage VALUES(?,?,?,?,?,?,?)",
                            (account, event, rid, date, grams, cost, int(estimated)))
        if cursor.rowcount:
            roll["remaining"] = max(0, round(roll["remaining"] - grams, 3))
            roll["estimated"] = roll["estimated"] or estimated


def change(db, account, state, scope, machine, msg, date):
    rolls = state["rolls"]
    action = msg["action"]
    rid = msg.get("roll")
    if action in ("create", "stock"):
        if len(rolls) >= MAX_ROLLS:
            raise ValueError
        rid = secrets.token_hex(5)
        while rid in rolls or any((r.get("code") or "").lower() == rid for r in rolls.values()):
            rid = secrets.token_hex(5)
        rolls[rid] = dict(archived=False, scope=None, bay=None, estimated=False)
    roll = rolls[rid]
    if roll["archived"] != (action == "restore"):
        raise ValueError
    if action in ("create", "assign"):
        slot = machine["slots"][msg["slot"]]
        if not slot["loaded"] or not slot["material"] or machine["busy"]:
            raise ValueError
        if slot["tag"] and any(r.get("tag") == slot["tag"] for k, r in rolls.items() if k != rid):
            raise ValueError
        if action == "create":
            roll.update(material=slot["material"], color=slot["color"])
        elif ((roll.get("tag") and roll["tag"] != slot["tag"])
              or slot["material"] not in (roll["material"], roll.get("reported_material"))):
            raise ValueError
        for other in rolls.values():
            if other["scope"] == scope and other["bay"] == slot["bay"]:
                unbind(other)
        bind(roll, scope, slot)
        state.get("review", {}).get(scope, {}).pop(slot["bay"], None)
    if action == "stock":
        if "slot" in msg or "roll" in msg:
            raise ValueError
        roll.update(material=label(msg["material"]), color=None, tag=None)
    if action in ("stock", "create", "edit"):
        if roll.get("scope") is not None:
            roll.setdefault("reported_material", roll["material"])
            roll.setdefault("reported_color", roll["color"])
        profile(rolls, rid, msg)
        capacity = amount(msg["capacity"])
        remaining = amount(msg["remaining"], capacity)
        if not capacity:
            raise ValueError
        if remaining != roll.get("remaining") or msg.get("weighed") is True:
            roll["estimated"] = False
        price = msg.get("price")
        roll.update(name=label(msg["name"]), capacity=capacity, remaining=remaining,
                    threshold=amount(msg["threshold"], capacity),
                    price=None if price is None else amount(price, 10000))
    if action == "consume":
        grams = amount(msg["grams"], roll["remaining"])
        if not grams:
            raise ValueError
        record(db, account, secrets.token_hex(16), date, {rid: grams}, rolls, False)
    if action in ("archive", "detach"):
        unbind(roll)
        if action == "detach":
            roll["tag"] = None
    if action in ("archive", "restore"):
        roll["archived"] = action == "archive"


def statistics(db, account, date):
    totals = {}
    for name, start in (("day", date), ("month", date[:7] + "-01"), ("all", "")):
        row = db.execute("""SELECT COALESCE(SUM(grams),0),SUM(cost),COUNT(*)-COUNT(cost),
            COALESCE(SUM(estimated),0) FROM spool_usage WHERE account=? AND day BETWEEN ? AND ?""",
            (account, start, date)).fetchone()
        totals[name] = dict(grams=round(row[0], 2), cost=round(row[1], 2) if row[1] is not None else None,
                            missing=row[2], estimated=bool(row[3]))
    return totals


def allocation(rolls, scope, machine, plan):
    paints = machine["paints"]
    if not paints or any(not p.get("grams") for p in paints) or sum(p["grams"] for p in paints) > 100000:
        return {}
    slots = list(machine["slots"].values())
    entries = {}
    if plan:
        if (plan["file"] != machine["file"] or len(plan["slots"]) != len(paints)
                or plan["until"] < time.time()):
            return {}
    for i, paint in enumerate(paints):
        if plan:
            matches = [s for s in slots if s["wire"] == plan["slots"][i]["wire"]]
        else:
            # Slicer color alone never proves which spool fed an external print.
            matches = [s for s in slots if s["fed"] and s["loaded"]]
            if len(paints) != 1:
                return {}
        if len(matches) != 1:
            return {}
        slot = matches[0]
        rid = locate(rolls, scope, slot)
        if (not rid or not paint["material"]
                or materials.match(paint["material"], slot["material"]) not in
                (("exact", "variant") if plan else ("exact",))
                or materials.match(paint["material"], rolls[rid]["material"]) not in
                (("exact", "variant") if plan else ("exact",))
                or plan and (rid != plan["slots"][i]["roll"] or paint["index"] != plan["slots"][i]["index"])):
            return {}
        entries[rid] = round(entries.get(rid, 0) + paint["grams"], 3)
    return entries


def settle(db, account, state, machines, date):
    rolls, active = state["rolls"], state["active"]
    for scope, machine in machines.items():
        pending = state["pending"].get(scope)
        if pending and pending["until"] < time.time():
            state["pending"].pop(scope)
        job = machine["job"]
        event = archive.fingerprint(scope, job)
        if job and event not in active and rolls:
            prior = db.execute("SELECT result FROM prints WHERE scope=? AND job=?", (scope, job)).fetchone()
            if prior and prior[0] != "active":
                continue
            if not machine["paints"] or (not machine.get("printing", True) and not pending):
                continue
            plan = state["pending"].pop(scope, None)
            entries = allocation(rolls, scope, machine, plan)
            active[event] = dict(scope=scope, job=job, entries=entries,
                               assigned={rid: rolls[rid]["bay"] for rid in entries}, since=time.time())
    for event, info in list(active.items()):
        scope, job = info["scope"], info["job"]
        for rid, bay in info["assigned"].items():
            if rolls[rid]["scope"] != scope or rolls[rid]["bay"] != bay:
                info["entries"] = {}
        row = db.execute("SELECT result FROM prints WHERE scope=? AND job=?", (scope, job)).fetchone()
        current = machines.get(scope, {})
        if current.get("job") == job and len(current["paints"]) == 1 and current.get("printing"):
            feeding = {locate(rolls, scope, s) for s in current["slots"].values() if s["fed"]}
            if feeding and feeding != set(info["entries"]):
                info["entries"] = {}
        if row and row[0] in ("finished", "failed", "cancelled"):
            if row[0] == "finished" and info["entries"]:
                record(db, account, event, date, info["entries"], rolls, True)
                state["last"][scope] = "booked"
            else:
                state["last"][scope] = "manual"
            del active[event]
        elif time.time() - info["since"] > 30 * 86400:
            del active[event]


def update(path, account, machines, date, scope=None, msg=None, plan=None):
    """One transaction covers receipt, balance, statistics and optimistic edit checks."""
    with archive._database(path) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS spool_state(account TEXT PRIMARY KEY, data TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS spool_usage(
            account TEXT, event TEXT, roll TEXT, day TEXT, grams REAL, cost REAL, estimated INTEGER,
            PRIMARY KEY(account,event,roll))""")
        db.execute("CREATE INDEX IF NOT EXISTS spool_days ON spool_usage(account,day)")
        old = db.execute("SELECT data FROM spool_state WHERE account=?", (account,)).fetchone()
        state = json.loads(old[0]) if old else dict(rolls={}, active={}, pending={}, last={}, revision=0)
        rolls = state["rolls"]
        reconcile(rolls, machines, state.setdefault("review", {}))
        settle(db, account, state, machines, date)
        if plan:
            state["pending"][scope] = plan
        evidence = {k: (v["busy"], v["slots"]) for k, v in machines.items()}
        if msg and msg["action"] != "list":
            if msg.get("revision") != archive.fingerprint(state, evidence):
                raise ValueError
            rid = msg.get("roll")
            if rid and any(rid in v["entries"] for v in state["active"].values()):
                raise ValueError
            if rid and (src := rolls[rid]["scope"]) and machines.get(src, {}).get("busy"):
                raise ValueError
            if msg["action"] in ("assign", "create"):
                target = machines[scope]["slots"][msg["slot"]]
                previous = locate(rolls, scope, target)
                if previous and any(previous in v["entries"] for v in state["active"].values()):
                    raise ValueError
                if target["tag"] and sum(s["tag"] == target["tag"] for m in machines.values()
                                         for s in m["slots"].values()) != 1:
                    raise ValueError
            change(db, account, state, scope, machines[scope], msg, date)
            state["revision"] += 1
        data = json.dumps(state)
        if not old or data != old[0]:
            db.execute("INSERT OR REPLACE INTO spool_state VALUES(?,?)", (account, data))
        # Read all spool balances in the same snapshot as the inventory. No
        # per-spool queries during background sync, no journal data in state.
        booked = {}
        if msg and rolls:
            for rid, grams, estimated in db.execute(
                "SELECT roll,SUM(grams),MAX(estimated) FROM spool_usage WHERE account=? GROUP BY roll",
                (account,),
            ):
                booked[rid] = (round(grams, 3), bool(estimated))
        return state, statistics(db, account, date), archive.fingerprint(state, evidence), booked


def usage(path, account, rid):
    with archive._database(path) as db:
        return db.execute("SELECT COALESCE(SUM(grams),0) FROM spool_usage WHERE account=? AND roll=?",
                          (account, rid)).fetchone()[0]


class Inventory:
    """No cloud requests. Only use data already accepted by the runtime and history."""

    def __init__(self, runtime):
        self.rt = runtime
        self.account = archive.fingerprint("spools", runtime.entry.data["account"])
        self.rolls = {}
        self.totals = {}
        self.last = {}
        self.error = False
        self.jobs = set()
        self.in_use = set()

    def machines(self):
        rt = self.rt
        machines = {}
        for pid, scope in rt.history.scopes.items():
            row = rt.jobs.get(pid, {})
            values = rt.current(pid)
            online = getattr(values.get("printer_online"), "value", None) == "on"
            tracked = rt._tracked.get(pid)
            job = None
            if (online and tracked and tracked == str(row.get("id")) and pid not in rt._last_result
                    and pid in rt._busy and str(row.get("printer_id")) == pid):
                job = archive.fingerprint("project", tracked)
            try:
                paints = files.paints(row) if job else []
            except (ValueError, RecursionError):
                paints = []
            machines[scope] = dict(slots=slot_data(values) if online else {}, job=job,
                                   busy=pid in rt._busy, paints=paints, printing=str(row.get("print_status")) == "1",
                                   file=archive.fingerprint("gcode", row.get("gcode_id")))
        return machines

    async def summary(self, pid, number):
        slot = slot_data(self.rt.current(pid)).get(number)
        rid = locate(self.rolls, self.rt.history.scopes[pid], slot) if slot and not self.error else None
        if not rid:
            return None
        roll = self.rolls[rid]
        try:
            used = await self.rt.history._db(usage, self.account, rid)
        except (OSError, sqlite3.Error):
            used = None
        return dict(remaining=roll["remaining"], estimated=roll["estimated"], capacity=roll["capacity"],
                    price=roll["price"], used=used)

    def level(self, pid, number):
        s = slot_data(self.rt.current(pid)).get(number)
        if not s or self.error:
            return {}
        rid = locate(self.rolls, self.rt.history.scopes[pid], s)
        if not rid:
            return {}
        roll = self.rolls[rid]
        return dict(remaining_g=roll["remaining"], capacity_g=roll["capacity"],
                    low=roll["remaining"] <= roll["threshold"], estimated=roll["estimated"])

    def estimate(self, pid, item, chosen):
        """Aggregate repeated spool selections. Unknown costs are never treated as zero."""
        slots = slot_data(self.rt.current(pid))
        scope = self.rt.history.scopes[pid]
        colors = item["paints"]
        if not chosen:
            chosen = [n for n, s in slots.items() if s["source"] == "external" and s["loaded"]]
        amounts = {}
        for i, n in enumerate(chosen):
            grams = colors[i]["grams"] if i < len(colors) else None
            if len(chosen) == 1 and grams is None:
                grams = item.get("grams")
            previous = amounts.get(n, 0)
            amounts[n] = None if grams is None or previous is None else round(previous + grams, 3)
        rows, evidence = [], []
        for n, grams in amounts.items():
            slot = slots.get(n)
            rid = locate(self.rolls, scope, slot) if slot and not self.error else None
            roll = self.rolls.get(rid, {})
            remaining, price = roll.get("remaining"), roll.get("price")
            after = round(remaining - grams, 3) if None not in (remaining, grams) else None
            cost = price * grams / 1000 if None not in (price, grams) else None
            rows.append(dict(slot=n, material=slot["material"] if slot else None, color=slot["color"] if slot else None,
                             grams=grams, remaining=remaining, after=after, cost=cost,
                             low=after is not None and after <= roll["threshold"]))
            evidence.append((rid, price, remaining, roll.get("threshold")))
        excluded = self.in_use.union(rid for rid, *_ in evidence if rid)
        for row in rows:
            if row["after"] is None or row["after"] >= 0:
                continue
            suggestion = replacement(self.rolls, scope, slots, slots[row["slot"]], row["grams"], excluded)
            if suggestion:
                row["replacement"] = suggestion
                excluded.add(suggestion["id"])
        total = sum(r["cost"] for r in rows) if rows and all(r["cost"] is not None for r in rows) else None
        return dict(rows=rows, cost=total, grams=item.get("grams"),
                    shortage=any(r["after"] is not None and r["after"] < 0 for r in rows)), archive.fingerprint(evidence)

    def decorate(self, pid, attrs):
        if self.error:
            return
        for group in attrs.get("filament", {}).values():
            for slot in group["spool_info"]:
                if slot["spool_loaded"]:
                    slot.update(self.level(pid, slot["display_slot"]))

    def remember(self, pid, item, payload):
        if not item.get("_gcode") or not payload["ams_info"]:
            return
        scope = self.rt.history.scopes[pid]
        slots = slot_data(self.rt.current(pid))
        chosen = []
        for mapping in payload["ams_info"]["ams_box_mapping"]:
            s = next((s for s in slots.values() if s["wire"] == mapping["ams_index"]), None)
            if not s:
                return
            chosen.append(dict(wire=s["wire"], roll=locate(self.rolls, scope, s), index=mapping["paint_index"]))
        self.schedule(pid, dict(file=archive.fingerprint("gcode", item["_gcode"]),
                                slots=chosen, until=time.time() + 600))

    def schedule(self, pid=None, plan=None):
        if self.rt._closed or not self.rt.history.started:
            return
        task = self.rt.hass.async_create_task(self.refresh(pid, plan=plan))
        self.jobs.add(task)
        task.add_done_callback(self.jobs.discard)

    async def close(self):
        if self.jobs:
            await asyncio.gather(*self.jobs, return_exceptions=True)

    async def refresh(self, pid=None, msg=None, plan=None):
        from homeassistant.util import dt as dt_util

        rt = self.rt
        scope = rt.history.scopes.get(pid)
        machines = self.machines()
        date = dt_util.now().date().isoformat()
        try:
            state, totals, revision, booked = await rt.history._db(
                update, self.account, machines, date, scope, msg, plan)
        except (OSError, sqlite3.Error, ValueError, KeyError):
            if msg:
                raise
            self.error = True
            return
        changed = self.error or self.rolls != state["rolls"] or self.totals != totals or self.last != state["last"]
        self.in_use = {rid for info in state["active"].values() for rid in info["entries"]}
        # An ambiguous chip can unbind a roll even while it is physically present.
        seen = [s["tag"] for machine in machines.values() for s in machine["slots"].values() if s["tag"]]
        self.in_use.update(rid for rid, r in state["rolls"].items() if r["scope"] is None and r.get("tag") in seen)
        self.rolls, self.totals, self.last = state["rolls"], totals, state["last"]
        self.error = False
        if changed:
            rt._notify()
        if not msg:
            return
        slots = []
        locations = {}
        for machine, data in machines.items():
            for s in data["slots"].values():
                if s["loaded"] and s["material"]:
                    rid = locate(self.rolls, machine, s)
                    if rid:
                        locations[rid] = (machine, s["slot"])
                    if machine == scope:
                        slots.append(dict(slot=s["slot"], color=s["color"], source=s["source"],
                                          box=s["box"], local_slot=s["local_slot"],
                                          ambiguous=bool(s["tag"] and seen.count(s["tag"]) > 1),
                                          previous=state["review"].get(scope, {}).get(s["bay"]) if not rid else None,
                                          linked=next((key for key, r in self.rolls.items()
                                                       if s["tag"] and r.get("tag") == s["tag"]), None),
                                          material=s["material"], tagged=bool(s["tag"]), roll=rid))
        inventory = []
        for rid, r in self.rolls.items():
            item = {k: v for k, v in r.items() if k not in ("scope", "bay", "tag")}
            item["used"], item["used_estimated"] = booked.get(rid, (0, False))
            current, number = locations.get(rid, (r["scope"], None))
            locked = bool(machines.get(current, {}).get("busy")) or any(
                rid in v["entries"] for v in state["active"].values())
            inventory.append(dict(item, id=rid, stored=not r["scope"] and rid not in self.in_use, tagged=bool(r.get("tag")), locked=locked,
                                  slot=number if current == scope else None, other=bool(current and current != scope)))
        return dict(revision=revision, rolls=inventory, slots=slots, stats=totals,
                    busy=machines[scope]["busy"], last=self.last.get(scope))
