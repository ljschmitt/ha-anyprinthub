"""One-time, device- and task-scoped object selection. No automatic writes."""
import asyncio
import time
from uuid import uuid4

from . import cooldowns, hardware
from .guide import flag, obj, part_ids


def require(value):
    if not value:
        raise ValueError("Stale or unavailable selection")


class Parts:
    def __init__(self, runtime):
        self.rt = runtime
        self.pending = {}
        self.views = {}
        self.blocked = {}

    def reset(self):
        for _, future in self.pending.values():
            if not future.done():
                future.set_result(None)
        self.views.clear()
        self.pending.clear()

    def receive(self, pid, data):
        if pid not in self.pending:
            return
        task, future = self.pending[pid]
        if (future.done() or str(data.get("taskid", data.get("task_id", task))) != task
                or str(data.get("printer_id", pid)) != pid):
            return
        ids = data.get("objects_skip_parts")
        if part_ids(ids, empty=True):
            future.set_result([str(x) for x in ids])

    def context(self, pid, authorize):
        rt = self.rt
        job = rt.jobs.get(pid, {})
        task = str(job.get("taskid") or job.get("id", ""))
        require(not rt._closed and authorize() and rt.cloud_status == "connected"
                and rt.api.profile == "slicer" and rt.entry.data.get("token") == rt.api.token
                and rt.mqtt_status == "ready" and rt.broker and pid in rt.broker.routes.values()
                and rt._homes.get(pid, {}).get("part_skip") is True
                and rt.hardware_view(pid).get("printing") and str(job.get("print_status")) == "1"
                and hardware.identifier(task) and rt._pending_commands.get(pid, 0) <= time.monotonic()
                and cooldowns(rt.hass).get(rt.entry.entry_id, 0) <= time.monotonic())
        return (rt._routes[pid]["key"], rt._broker_generation, str(job["id"]), task)

    async def inspect(self, pid, context, authorize):
        rt = self.rt
        task = context[-1]
        data = obj(await rt.api.parts(pid, task))
        require(str(data.get("printer_id", pid)) == pid and str(data.get("taskid", data.get("task_id", task))) == task)
        if flag(data.get("file_support_skip")) is not True:
            return "file"
        if flag(data.get("firmware_support_skip")) is not True:
            return "firmware"
        items = data.get("objects_skip_parts")
        require(part_ids(items))
        if len(items) < 2:
            return "single"
        require(self.context(pid, authorize) == context)
        future = asyncio.get_running_loop().create_future()
        self.pending[pid] = task, future
        try:
            await rt.api.skipped(pid, task)
            previous = await asyncio.wait_for(future, timeout=6)
        finally:
            self.pending.pop(pid, None)
        require(previous is not None and set(previous).issubset(map(str, items)))
        require(self.context(pid, authorize) == context)
        return items, [i for i, x in enumerate(items) if str(x) in previous]

    async def request(self, pid, authorize, revision=None, indices=None):
        rt = self.rt
        require(not rt._lock.locked() and time.monotonic() >= self.blocked.get(pid, 0))
        async with rt._lock:
            context = self.context(pid, authorize)
            previous = self.views.pop(pid, None)
            if revision is not None:
                require(previous and previous[0] == revision and previous[1] > time.monotonic()
                        and previous[2] == context and indices and all(type(i) is int for i in indices))
                rt._confirm(pid)
                await rt._sync_account()
                require(self.context(pid, authorize) == context)
            result = await self.inspect(pid, context, authorize)
            if isinstance(result, str):
                return {"reason": result}
            items, skipped = result
            if revision is None:
                token = uuid4().hex
                self.views[pid] = token, time.monotonic() + 90, context, result
                return {"revision": token, "items": list(map(str, items)), "skipped": skipped}
            require(previous[3] == result and previous[1] > time.monotonic())
            chosen = set(indices)
            require(len(chosen) == len(indices) and chosen.isdisjoint(skipped)
                    and chosen.union(skipped) < set(range(len(items))))
            # 1238 carries no task ID. Check the current cloud project after MQTT as well.
            jobs = await rt.api.projects({pid})
            job = jobs.get(pid, {})
            require(str(job.get("printer_id")) == pid and str(job.get("id")) == context[2] and str(job.get("taskid") or job.get("id")) == context[-1]
                    and str(job.get("pause")) == "0" and str(job.get("print_status")) == "1"
                    and str(job.get("delete", 0)) == "0" and self.context(pid, authorize) == context
                    and previous[1] > time.monotonic())
            self.blocked[pid] = time.monotonic() + 15
            await rt.api.skip(pid, [items[i] for i in sorted(chosen.union(skipped))])
            rt._confirm(pid)
            return {"sent": True}
