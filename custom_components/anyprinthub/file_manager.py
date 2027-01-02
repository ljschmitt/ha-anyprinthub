"""Transient file browsers scoped to one HA connection and one printer."""

import asyncio
from base64 import b64encode
from dataclasses import dataclass, field
import secrets
import sqlite3
import time

from . import archive, files, materials
from .cloud import CloudError
from .image import load_picture
from .models import KOBRA_X
from .transfer import Transfer
from .telemetry import ACTIVE, PREPARATION


def public(item):
    return {k: v for k, v in item.items() if not k.startswith("_")}


def token():
    return secrets.token_urlsafe(18)


@dataclass
class Browser:
    source: str
    route: dict
    path: str = "/"
    items: dict = field(default_factory=dict)
    page: int = 0
    more: bool = True
    space: dict = field(default_factory=dict)
    retain_upload: bool = False
    strict: bool = False
    read_only: bool = False
    alternate_id: str | None = None
    reason: str | None = None
    checked_ids: set = field(default_factory=set)
    deletion: tuple | None = None
    selected: tuple | None = None
    review: tuple | None = None
    expires: float = field(default_factory=lambda: time.monotonic() + 600)

    def add(self, rows):
        for row in rows:
            if row:
                self.items[token()] = row

    def listing(self):
        return dict(path=self.path, space=self.space, more=self.more, read_only=self.read_only,
                    reason=self.reason if self.read_only else None,
                    can_verify=bool(self.read_only and self.alternate_id and self.items),
                    items=[dict(key=k, locked=bool(self.alternate_id and not v["folder"] and not FileManager.fingerprint(v)), **public(v)) for k, v in self.items.items()])


class FileManager:
    def __init__(self, runtime):
        self.rt = runtime
        self.browsers = {}
        self.pending = {}
        self.connection = 0
        self.active_actions = set()
        self.mutations = set()
        self.deletions = {}
        self.transfer = None
        self.cooldown = {}
        self.objects = {}
        self.upcoming = {}
        self.saved_preview = {}
        self.counts = {}
        self.directory_state = {}
        self.last_refresh = {}
        self.images = asyncio.Semaphore(3)
        self.timer = None

    def disconnect(self):
        self.connection += 1
        for key, browser in list(self.browsers.items()):
            if browser.source in ("local", "usb"):
                self.browsers.pop(key, None)
        for _, queue in self.deletions.values():
            if not queue.full():
                queue.put_nowait(None)
        for _, _, queue in self.pending.values():
            if not queue.full():
                queue.put_nowait(None)

    async def close(self):
        self.disconnect()
        if self.transfer:
            await self.transfer.close()
        self.browsers.clear()
        self.objects.clear()
        self.upcoming.clear()
        self.saved_preview.clear()
        if self.timer:
            self.timer.cancel()

    def expire(self):
        self.timer = None
        now = time.monotonic()
        self.browsers = {k: b for k, b in self.browsers.items() if b.expires > now}
        tx = self.transfer
        if tx and tx.expires <= now:
            self.rt.hass.async_create_task(tx.close())
        if self.browsers or (tx and tx.expires > now and tx.phase != "closed"):
            self.timer = asyncio.get_running_loop().call_later(60, self.expire)

    def receive(self, pid, report):
        if pid not in self.pending:
            return
        expected, path, queue = self.pending[pid]
        source, actual, msgid, items = report
        if source != expected:
            self.directory_state[pid, expected] = "source_mismatch"
            return
        if isinstance(actual, str):
            actual = actual.replace("\\", "/")
            actual = "/" + actual.strip("/")
        if actual not in (path, None):
            self.directory_state[pid, expected] = "path_mismatch"
            return
        if not queue.full():
            queue.put_nowait((msgid, items, actual))

    def remember_count(self, pid, browser):
        if browser.path != "/":
            return
        self.counts[pid, browser.source] = {
            "files": sum(not item["folder"] for item in browser.items.values()),
            "folders": sum(item["folder"] for item in browser.items.values()),
            "more": browser.more, "updated": int(time.time()),
        }
        if self.rt.entry.options.get("file_names") is True:
            info = []
            for item in list(browser.items.values())[:100]:
                size = item.get("size")
                row = dict(name=item["name"], size_mb=size / 1e6 if size else size)
                if browser.source == "cloud":
                    row["id"] = item.get("_id")
                else:
                    row.update(path=browser.path, is_dir=item["folder"])
                info.append(row)
            self.counts[pid, browser.source].update(file_info=info, info_truncated=len(browser.items) > 100)
            names = [item["name"] for item in browser.items.values() if not item["folder"]]
            self.counts[pid, browser.source].update(file_names=names[:100], truncated=len(names) > 100)
        self.rt._notify()

    async def refresh_root(self, pid, source):
        now = time.monotonic()
        if self.last_refresh.get((pid, source), -60) + 15 > now or not self.ready_source(pid, source):
            raise ValueError
        self.last_refresh[pid, source] = now
        browser = Browser(source, dict(self.rt._routes[pid]))
        if source == "cloud":
            await self.page(pid, browser)
        else:
            await self.directory(pid, browser, lambda: self.ready_source(pid, source))

    def ready_source(self, pid, source):
        rt = self.rt
        if source == "cloud":
            return not rt._closed and rt.cloud_status == "connected" and bool(rt._routes.get(pid))
        return (self.ready(pid, True) and (source != "usb" or
                getattr(rt.current(pid).get("peripheral_usb"), "value", None) != "off"))

    def ready(self, pid, directory=False):
        rt = self.rt
        profile = rt.profile(pid)
        values = rt.current(pid)

        def value(key):
            return getattr(values.get(key), "value", None)

        if (rt._closed or rt.firmware.locked(pid) or profile.model.observation_only or rt.cloud_status != "connected" or not rt._routes.get(pid, {}).get("key")
                or not profile.model.label or profile.model.conflict
                or rt.api.profile not in ("android", "slicer") or value("printer_online") != "on"):
            return False
        if directory:
            return rt.mqtt_status == "ready" and 2 in (profile.functions or ())
        return (profile.model.technology == "fdm" and pid in rt._cloud_idle and pid not in rt._busy
                and value("work_state") == "free" and value("job_state") not in ACTIVE | {"paused"}
                and value("job_phase") not in PREPARATION and pid not in rt._ace_finish
                and pid not in rt._hardware_pending and pid not in self.pending
                and not (pid in rt._ace_pending and rt._ace_pending[pid][3] > time.monotonic())
                and self.cooldown.get(pid, 0) <= time.monotonic())

    async def directory(self, pid, browser, authorize, internal=False):
        rt = self.rt
        source, path = browser.source, browser.path
        if not internal and rt._lock.locked():
            # A background poll can overlap a manual folder request.
            async with asyncio.timeout(6):
                async with rt._lock:
                    pass
        if (pid in self.pending or not self.ready(pid, True) or not authorize()
                or rt._routes.get(pid) != browser.route
                or source == "usb" and getattr(rt.current(pid).get("peripheral_usb"), "value", None) == "off"):
            raise ValueError
        connection = self.connection
        queue = asyncio.Queue(4)
        self.pending[pid] = source, path, queue
        self.directory_state[pid, source] = "no_reply"
        try:
            expected = await rt.api.file_order(files.directory_order(pid, source, path))
            fallback = None
            async with asyncio.timeout(12):
                while True:
                    try:
                        response = await asyncio.wait_for(queue.get(), 1 if fallback else None)
                    except TimeoutError:
                        if not fallback:
                            raise
                        items, state, browser.alternate_id = fallback
                        browser.read_only = True
                        break
                    if not response:
                        raise ValueError
                    msgid, items, actual = response
                    missing = msgid is None or (type(msgid) in (str, int) and str(msgid) in ("", "0"))
                    if not missing and str(msgid) == expected:
                        state = "matched"
                        break
                    self.directory_state[pid, source] = "id_mismatch"
                    # Kobra X may generate its own message ID. Prefer an exact reply.
                    # Never use an ambiguous response for a print or delete operation.
                    kobra = rt.profile(pid).model.number == KOBRA_X
                    if ((actual == path or actual is None and path == "/")
                            and (not browser.strict and missing or kobra)):
                        # V1 remembers the pending path. Only infer the root, never subfolders.
                        # The per-printer queue is bound to the drive and connection.
                        alternate = (str(msgid) if kobra and (actual == path or actual is None and path == "/") and not missing
                                     and type(msgid) in (str, int) and 0 < len(str(msgid).strip()) <= 128 else None)
                        if fallback and (fallback[0] != items or fallback[2] != alternate):
                            self.directory_state[pid, source] = "ambiguous"
                            raise ValueError
                        reason = "no_id" if missing else "no_path" if actual is None else "read_only"
                        fallback = items, reason, alternate
            if (self.connection != connection or not self.ready_source(pid, source)
                    or rt._routes.get(pid) != browser.route or not authorize()):
                raise ValueError
            self.directory_state[pid, source] = state
            browser.reason = state
            browser.add(items)
            browser.more = False
            self.remember_count(pid, browser)
        finally:
            self.pending.pop(pid, None)
            rt._notify()

    @staticmethod
    def corroborate(browser, check, item=None):
        """For device-generated IDs require independent, identical inventory snapshots."""
        if not check.read_only:
            return
        if (not browser.alternate_id or not check.alternate_id
                or (browser.reason == "no_path" or check.reason == "no_path") and browser.path != "/"
                or check.alternate_id in browser.checked_ids | {browser.alternate_id}
                or browser.path != check.path or browser.source != check.source
                or browser.route != check.route or not browser.items
                or sorted(browser.items.values(), key=lambda row: row["name"])
                != sorted(check.items.values(), key=lambda row: row["name"])):
            raise ValueError
        if item is not None and not FileManager.fingerprint(item):
            raise ValueError
        browser.checked_ids.update((browser.alternate_id, check.alternate_id))
        browser.read_only = False

    @staticmethod
    def fingerprint(item):
        return all((files.number(item.get(k)) or 0) > 0 for k in ("size", "date"))

    async def page(self, pid, browser):
        page = browser.page + 1
        if not browser.more or page > 100:
            raise ValueError
        rows = await self.rt.api.file_page(page)
        model = self.rt.profile(pid).model
        seen = {v["_id"] for v in browser.items.values()}
        for row in rows:
            item = files.cloud_item(row, page, model)
            if item and item["_id"] not in seen:
                browser.add([item])
                seen.add(item["_id"])
        browser.page = page
        browser.more = len(rows) == files.LIMIT and page < 100
        self.remember_count(pid, browser)
        if page == 1:
            try:
                browser.space = await self.rt.api.space()
            except CloudError:
                pass

    async def preview(self, pid, item, small):
        if "_image" in item:
            return item["_image"]
        async with self.images:
            if "_id" in item:
                picture = await load_picture(self.rt, item["_url"], small) if item["_url"] else None
                return b64encode(picture).decode("ascii") if picture else None
            try:
                history = self.rt.history
                return await history._db(archive.file_preview, history.scopes[pid], item["name"])
            except (OSError, sqlite3.Error):
                return None

    async def enrich(self, item):
        if item.get("_gcode") and not item["paints"] and not item["reason"]:
            item["paints"] = await self.rt.api.file_colors(item)
            if item.get("grams") is None:
                item["grams"] = files.weight(item["paints"])

    def view(self, pid, item):
        view = files.preparation(self.rt.profile(pid), self.rt.current(pid), item)
        if not self.ready(pid) and not view["reason"]:
            view["reason"] = "busy"
        return view

    def deleted(self, pid, report):
        if pid in self.deletions:
            source, queue = self.deletions[pid]
            if report[0] == source and not queue.full():
                queue.put_nowait(report[1])

    async def remove(self, pid, browser, item, valid):
        rt = self.rt
        if rt._lock.locked() or not self.ready(pid) or pid in self.deletions:
            raise ValueError
        async with rt._lock:
            rt._confirm(pid)
            await rt._sync_account()
            rt._notify()
            if not valid() or not self.ready(pid):
                raise ValueError
            if browser.source == "cloud":
                rows = await rt.api.file_page(item["_page"])
                fresh, = [files.cloud_item(row, item["_page"], rt.profile(pid).model)
                          for row in rows if isinstance(row, dict) and row.get("id") == item["_id"]]
                if (not fresh or not valid() or not self.ready(pid)
                        or any(fresh[k] != item[k] for k in ("name", "date", "size", "_gcode"))):
                    raise ValueError
                await rt.api.remove_file(item["_id"])
                return
            # Explicit confirmation covers re-listing this folder and one delete request.
            check = Browser(browser.source, browser.route, browser.path, strict=browser.strict)
            await self.directory(pid, check, valid, internal=True)
            self.corroborate(browser, check, item)
            if (not valid() or not self.ready(pid) or not self.ready(pid, True)
                    or list(check.items.values()).count(item) != 1):
                raise ValueError
            queue = asyncio.Queue(4)
            self.deletions[pid] = browser.source, queue
            try:
                order = files.delete_order(pid, browser.source, browser.path, item)
                expected = await rt.api.file_order(order)
                async with asyncio.timeout(12):
                    while True:
                        ack = await queue.get()
                        if ack is None:
                            raise ValueError
                        if ack == expected:
                            return
            finally:
                self.deletions.pop(pid, None)

    def job_preview(self, pid):
        """One short-lived preview per printer, invalidated on a different route or job."""
        rt = self.rt
        job = rt.jobs.get(pid, {})
        route = rt._routes.get(pid)
        active = (pid in rt._busy and str(job.get("printer_id")) == pid and job.get("id")
                  and pid not in rt._last_result and rt.profile(pid).model.technology == "fdm")
        context = (route, str(job.get("id")), job.get("gcode_name"))
        if not active:
            self.objects.pop(pid, None)
        elif self.objects.get(pid, {}).get("context") != context:
            self.objects[pid] = {"context": context, "key": token(), "data": None}
        saved = self.saved_preview.get(pid)
        if saved and (saved["expires"] < time.monotonic() or saved["route"] != route):
            self.saved_preview.pop(pid, None)
        elif (saved and active and context[2] == saved["name"] and not self.objects[pid]["data"]
              and str(job.get("file_id")) == str(saved["file"])):
            self.objects[pid].update(data=saved["data"], animation=saved["animation"])
        pending = self.upcoming.get(pid)
        if pending and (pending["expires"] < time.monotonic() or pending["route"] != route):
            self.upcoming.pop(pid, None)
        elif pending and active and context[2]:
            self.upcoming.pop(pid, None)
            if (pending["name"] == context[2] and str(job.get("file_id") or pending["file"]) == str(pending["file"])):
                self.objects[pid]["data"] = pending["data"]
                self.objects[pid]["animation"] = pending.get("animation")
        return self.objects.get(pid, {})

    async def transfer_action(self, identity, msg, authorize):
        action = msg["action"]
        pid = identity[1]
        rt = self.rt
        tx = self.transfer
        if rt.profile(pid).model.observation_only or rt.profile(pid).model.technology != "fdm":
            raise ValueError
        if action == "begin":
            if tx and tx.phase != "closed":
                if tx.owner != identity or tx.phase in ("reserving", "sending", "claiming"):
                    raise ValueError
                await tx.close()
            self.transfer = Transfer(rt, identity, authorize, msg["name"], msg["size"])
            if not self.timer:
                self.expire()
            return {"key": self.transfer.key}
        if not tx or tx.owner != identity or msg["key"] != tx.key:
            raise ValueError
        if action == "progress":
            return {"phase": tx.phase, "sent": tx.sent}
        if action == "abort":
            await tx.close()
            browser = self.browsers.get(identity)
            if browser and browser.source == "upload" and tx.key in browser.items:
                self.browsers.pop(identity, None)
            return {}
        if action == "save":
            if msg.get("confirmed") is not True:
                raise ValueError
            browser = self.browsers.get(identity)
            if not browser or browser.source != "upload" or tx.key not in browser.items:
                raise ValueError
            file_id = await tx.send(False)
            item = browser.items[tx.key]
            if files.identifier(file_id) and item.get("_paths"):
                self.saved_preview[pid] = dict(route=browser.route, file=file_id, name=item["name"],
                                               data=item["_paths"], animation=item.get("_animation"),
                                               expires=time.monotonic() + 3600)
            return {"saved": True}
        try:
            if "plate" in msg and (msg.get("preview_job") or not tx.name.lower().endswith(".3mf")):
                raise ValueError
            item = await tx.inspect(rt.profile(pid).model, msg.get("plate"))
            if tx.phase == "preview" and not msg.get("preview_job"):
                return dict(public(item), preview_only=True, paths=item.get("_paths"), image=item.get("_image"))
        except (ValueError, OSError):
            await tx.close()
            raise
        if msg.get("preview_job"):
            try:
                view = self.job_preview(pid)
                if (not view or view["key"] != msg["preview_job"] or not item.get("_paths")
                        or view["context"][2] != item["name"] or not authorize()):
                    raise ValueError
                view["data"] = item["_paths"]
                view["animation"] = item.get("_animation")
                file_id = files.identifier(rt.jobs[pid].get("file_id"))
                if file_id:
                    self.saved_preview[pid] = dict(route=view["context"][0], file=file_id, name=item["name"],
                                                   data=view["data"], animation=view["animation"],
                                                   expires=time.monotonic() + 3600)
                return {"paths": view["data"], "animation": view["animation"]}
            finally:
                await tx.close()
        browser = Browser("upload", dict(rt._routes.get(pid) or {}), more=False)
        browser.items[tx.key] = item
        self.browsers[identity] = browser
        return dict(key=tx.key, **public(item))

    async def request(self, owner, pid, msg, authorize):
        mutation = msg["action"] in ("start", "delete", "save")
        if mutation:
            if pid in self.mutations:
                raise ValueError
            self.mutations.add(pid)
        rt, api = self.rt, self.rt.api
        try:
            return await self._request(owner, pid, msg, authorize)
        except CloudError as error:
            if error.reason in {"invalid_auth", "wrong_account", "rate_limited"}:
                async with rt._lock:
                    if not rt._closed and rt.api is api and rt.cloud_status not in {"invalid_auth", "wrong_account"}:
                        await rt._request_failure(error)
                        rt._notify()
            raise
        finally:
            if mutation:
                self.mutations.discard(pid)

    async def _request(self, owner, pid, msg, authorize):
        rt = self.rt
        action = msg["action"]
        identity = owner, pid
        if action == "object":
            view = self.job_preview(pid)
            if not view or view["key"] != msg.get("key"):
                raise ValueError
            return {"paths": view["data"], "animation": view.get("animation")}
        if action in ("begin", "inspect", "save", "progress", "abort"):
            return await self.transfer_action(identity, msg, authorize)
        b = self.browsers.get(identity)
        route = rt._routes.get(pid) or {}
        key = msg.get("key")
        if action in ("cloud", "directory"):
            source = "cloud" if action == "cloud" else msg["source"]
            new = Browser(source, dict(route))
            if action == "cloud":
                await self.page(pid, new)
            else:
                if key:
                    if (not b or b.route != route or b.source != source or b.expires <= time.monotonic()):
                        raise ValueError
                    if key == "parent":
                        new.path = b.path.rsplit("/", 1)[0] or "/"
                    elif b.items[key]["folder"]:
                        new.path = b.path.rstrip("/") + "/" + b.items[key]["name"]
                    else:
                        raise ValueError
                if msg.get("confirmed") is not True:
                    raise ValueError
                await self.directory(pid, new, authorize)
            if not authorize() or self.browsers.get(identity) is not b:
                raise ValueError
            self.browsers[identity] = new
            if not self.timer:
                self.expire()
            return new.listing()

        def valid():
            return (b and b.expires > time.monotonic() and self.browsers.get(identity) is b
                    and rt._routes.get(pid) == b.route and authorize())

        if action == "verify" and valid() and b.read_only and b.alternate_id and msg.get("confirmed") is True:
            check = Browser(b.source, b.route, b.path, strict=True)
            await self.directory(pid, check, valid)
            if not valid():
                raise ValueError
            if check.read_only:
                self.corroborate(b, check)
            else:
                self.browsers[identity] = b = check
            self.directory_state[pid, b.source] = "verified" if b.alternate_id else "matched"
            self.rt._notify()
            return b.listing()
        if not valid() or b.read_only:
            raise ValueError
        if action == "more" and b.source == "cloud":
            await self.page(pid, b)
            return b.listing()
        if action == "delete":
            deletion, b.deletion = b.deletion, None
            if not deletion or msg.get("confirmed") is not True or deletion[0] != key or deletion[1] < time.monotonic():
                raise ValueError
            item = b.items[deletion[2]]
            b.review = b.selected = None
            await self.remove(pid, b, item, lambda: valid() and deletion[1] >= time.monotonic())
            del b.items[deletion[2]]
            return {"deleted": True}
        if action == "start":
            review, b.review = b.review, None
            if not review or review[0] != key or msg.get("confirmed") is not True or rt._lock.locked():
                raise ValueError
            _, expiry, item, view, payload, chosen, evidence = review

            def stock_ok():
                quote, current = rt.rolls.estimate(pid, item, chosen)
                return not quote["shortage"] and evidence == current

            if not stock_ok() or expiry < time.monotonic() or not self.ready(pid):
                raise ValueError
            if b.source == "upload":
                tx = self.transfer
                if (not tx or tx.owner != identity or tx.key not in b.items or not valid()
                        or self.view(pid, item) != view):
                    raise ValueError
                payload["data"]["file_id"] = await tx.send(not b.retain_upload)
                payload["data"]["is_delete_file"] = int(not b.retain_upload)
                if b.retain_upload:
                    await rt.api.wait_for_project(payload["data"]["file_id"], item, rt.profile(pid).model,
                                                  lambda: valid() and self.ready(pid) and stock_ok())
                if not valid() or expiry < time.monotonic():
                    raise ValueError
            async with rt._lock:
                if not self.ready(pid) or expiry < time.monotonic():
                    raise ValueError
                if b.source == "cloud":
                    rows = await rt.api.file_page(item["_page"])
                    fresh, = [files.cloud_item(row, item["_page"], rt.profile(pid).model)
                              for row in rows if isinstance(row, dict) and row.get("id") == item["_id"]]
                    if not fresh:
                        raise ValueError
                    await self.enrich(fresh)
                    if {**fresh, "_url": ""} != {**item, "_url": ""}:
                        raise ValueError
                rt._confirm(pid)
                await rt._sync_account()
                rt._notify()
                if b.source in ("local", "usb"):
                    if not valid() or not self.ready(pid) or expiry < time.monotonic():
                        raise ValueError
                    check = Browser(b.source, b.route, b.path, strict=True)
                    await self.directory(pid, check, valid, internal=True)
                    self.corroborate(b, check, item)
                    if list(check.items.values()).count(item) != 1:
                        raise ValueError
                if (b.source == "usb" and getattr(rt.current(pid).get("peripheral_usb"), "value", None) == "off"):
                    raise ValueError
                if (not valid() or not stock_ok() or expiry < time.monotonic() or self.view(pid, item) != view
                        or not self.ready(pid) or b.source in ("local", "usb") and not self.ready(pid, True)):
                    raise ValueError
                if view["mapped"]:
                    cloud = rt._ace_cloud.get(pid, {})
                    confirmed = {s["display_slot"]: s for group in cloud.values() for s in group["spool_info"]}
                    for slot in view["slots"]:
                        actual = confirmed.get(slot["slot"])
                        if (not actual or actual["ams_index"] != slot["wire"] or actual["color"] != slot["color"]
                                or actual["material_type"] != slot["material"]):
                            raise ValueError
                self.cooldown[pid] = time.monotonic() + 90
                rt._confirm(pid)
                await rt.api.file_order(payload)
                if b.source in ("cloud", "upload"):
                    rt.notice(pid, "print_cloud_start", source=b.source)
                    rt._notify()
                self.upcoming.pop(pid, None)
                if b.source == "upload" and item.get("_paths"):
                    animation = dict(item.get("_animation") or {})
                    mapping = (payload.get("ams_info") or {}).get("ams_box_mapping", [])
                    if mapping:
                        animation.update(colors={str(m["paint_index"]): m["ams_color"] for m in mapping}, mapped=True)
                    self.upcoming[pid] = dict(route=route, name=item["name"], data=item["_paths"],
                                              animation=animation,
                                              file=payload["data"]["file_id"], expires=time.monotonic()+300)
                rt.rolls.remember(pid, item, payload)
                return {"accepted": True}

        item = b.items[key]
        if item["folder"] or (b.alternate_id and not self.fingerprint(item)):
            raise ValueError
        if action == "delete_review":
            if b.source == "upload" or not self.ready(pid):
                raise ValueError
            b.deletion = token(), time.monotonic() + 60, key
            b.review = None
            return dict(ticket=b.deletion[0], source=b.source, path=b.path, name=item["name"], size=item["size"])
        if action == "preview":
            result = {"image": await self.preview(pid, item, msg.get("small", True))}
            if not msg.get("small", True) and item.get("_paths"):
                result["paths"] = item["_paths"]
            return result
        if action == "detail":
            b.review = b.selected = None
            try:
                await self.enrich(item)
            except (CloudError, ValueError, RecursionError):
                item["reason"] = "metadata"
            view = self.view(pid, item)
            b.selected = key, view
            slots = [{k: v for k, v in s.items() if k != "wire"} for s in view["slots"]]
            for slot in slots:
                slot.update(self.rt.rolls.level(pid, slot["slot"]))
            detail = dict(public(item), **{**view, "slots": slots})
            detail["suggestions"] = materials.suggestions(item["paints"], slots)
            if b.source == "cloud":
                detail["file_id"] = item["_id"]
            return detail
        if action != "review" or b.selected != (key, self.view(pid, item)):
            raise ValueError
        view = b.selected[1]
        chosen, options = msg["slots"], msg["options"]
        order = files.start_order(pid, b.source, b.path, item, view, chosen, options,
                                  variants=msg.get("variants") is True)
        quote, evidence = rt.rolls.estimate(pid, item, chosen)
        b.review = None if quote["shortage"] else (token(), time.monotonic() + 60, item, view, order, chosen, evidence)
        return dict(ticket=b.review[0] if b.review else None, estimate=quote, model=view["model"], name=item["name"], path=b.path,
                    source=b.source, slots=chosen, options=options)
