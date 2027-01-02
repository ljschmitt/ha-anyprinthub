"""Account-scoped printer API with explicit operations and external credentials."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import string
import time
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlsplit

from yarl import URL

import aiohttp

from . import ace, files, guide, hardware, materials, workbench
from .capabilities import RESIN

ROOT = "https://cloud-universe.anycubic.com/p/p/workbench/api"
LOGIN = "/v3/public/loginWithAccessToken"
PROFILE = "/user/profile/userInfo"
PRINTERS = "/work/printer/getPrinters"
INFO = "/v2/printer/info"
PROJECT_INFO = "/v2/project/info"
PROJECTS = "/work/project/getProjects"
PROPERTIES = "/v5/printer/properties/query"
ORDER = "/work/operation/sendOrder"
UPDATE_PRINTER = "/work/printer/update_version"
UPDATE_ACE = "/v2/printer/update_multi_color_box_version"
FILES = "/work/index/files"
STORE = "/work/index/getUserStore"
GCODE = "/work/gcode/infoFdm"
LOCK = "/v2/cloud_storage/lockStorageSpace"
UNLOCK = "/v2/cloud_storage/unlockStorageSpace"
CLAIM = "/v2/profile/newUploadFile"
DELETE = "/work/index/delFiles"
FILE_WRITES = (LOCK, UNLOCK, CLAIM, DELETE)
PRINT_ACTIONS = {"pause_print": 2, "resume_print": 3, "cancel_print": 4}
MAX_BYTES = 2 * 1024 * 1024


def retry_deadline(status, headers, body=None) -> float:
    """Some endpoints signal throttling in a successful HTTP response."""
    retry = headers.get("Retry-After", "")
    body = body if isinstance(body, dict) else {}
    limited = status == 429 or body.get("code") in (429, "429") or any(
        phrase in value.casefold()
        for value in (body.get("msg"), body.get("error_description")) if isinstance(value, str)
        for phrase in ("too frequent", "too many requests", "rate limit")
    )
    if not limited and not (status == 503 and retry):
        return 0
    delay = 300
    if isinstance(retry, str) and 0 < len(retry) <= 128:
        try:
            if retry.isascii() and retry.isdigit():
                delay = int(retry)
            else:
                date = parsedate_to_datetime(retry)
                if date.tzinfo:
                    delay = date.timestamp() - time.time()
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    return time.monotonic() + min(86400, max(30, delay))


class CloudError(Exception):
    """Fixed errors only. Never include request or response content."""

    def __init__(self, reason="cannot_connect", status=None, code=None, retry_at=0):
        self.retry_at = retry_at
        self.reason = reason
        self.status = status
        self.code = code if type(code) is int and abs(code) < 10**6 else None
        super().__init__(reason)


@dataclass(frozen=True, repr=False)
class Application:
    app_id: str
    app_secret: str
    client_id: str | None = None

    @classmethod
    def load(cls, directory: Path) -> Application:
        path = directory / "application.json"
        try:
            # Never mix sources when only part of the deployment configuration exists.
            keys = ("app_id", "app_secret", "client_id")
            values = {key: os.environ["ANYPRINTHUB_" + key.upper()] for key in keys
                      if "ANYPRINTHUB_" + key.upper() in os.environ}
            if not values:
                if directory.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size > 8192:
                    raise ValueError
                values = json.loads(path.read_text(encoding="utf-8-sig"))
            result = cls(values["app_id"], values["app_secret"], values.get("client_id"))
            fields = [result.app_id, result.app_secret]
            if result.client_id is not None:
                fields.append(result.client_id)
            if not all(isinstance(v, str) and 0 < len(v) <= 1024 and v.isprintable()
                       and v.strip() == v for v in fields):
                raise ValueError
            return result
        except (OSError, KeyError, TypeError, ValueError, RecursionError):
            raise CloudError("application_missing") from None

    def headers(self, session_token: str | None, profile="slicer", device_id=None) -> dict[str, str]:
        if profile not in {"slicer", "web", "android"}:
            raise CloudError("invalid_auth")
        if profile == "android":
            if not valid_token(device_id) or len(device_id) > 128:
                raise CloudError("invalid_auth")
            nonce = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(22))
        else:
            nonce = str(uuid4())
        timestamp = str(time.time_ns() // 1_000_000)
        version = {"slicer": "V3.0.0", "web": "1.0.0", "android": "1.4.8"}[profile]
        # Wire format required by the existing Anycubic API.
        material = f"{self.app_id}{timestamp}{version}{self.app_secret}{nonce}{self.app_id}"
        headers = {
            "User-Agent": f"{aiohttp.http.SERVER_SOFTWARE} AnyPrintHub/2",
            "Xx-Device-Type": "pcf" if profile == "slicer" else profile,
            "Xx-Is-Cn": "0" if profile == "android" else "1",
            "Xx-Nonce": nonce,
            "Xx-Timestamp": timestamp,
            "Xx-Version": version,
            "Xx-Signature": hashlib.md5(material.encode()).hexdigest(),
            "XX-LANGUAGE": "US",
            "Content-Type": "application/json",
        }
        if profile == "web":
            headers["Origin"] = "https://uc.makeronline.com"
        elif profile == "android":
            headers["XX-Device-Id"] = device_id
        if session_token:
            headers["XX-Token"] = session_token
        return headers


def valid_token(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 20000 and value.isascii() and all(
        32 < ord(c) < 127 for c in value
    )


@dataclass(repr=False)
class Cloud:
    session: aiohttp.ClientSession
    application: Application
    token: str | None = None
    account: str = ""
    email: str = ""
    profile: str = "slicer"
    device_id: str | None = None
    retry_at: float = field(default=0, init=False)

    observer: object = field(default=None, init=False, repr=False)

    async def _request(self, path, **kwargs):
        # Record only fixed categories for polling, never URLs, account IDs, bodies or headers.
        category = {PRINTERS: "printers", INFO: "detail", PROJECTS: "projects",
                    PROFILE: "account"}.get(path)
        started = time.monotonic()
        result = "error"
        try:
            data = await self._send_request(path, **kwargs)
            result = "ok"
            return data
        except CloudError as error:
            if error.reason in ("invalid_auth", "rate_limited", "cannot_connect"):
                result = error.reason
            raise
        finally:
            if category and self.observer:
                self.observer(kwargs.get("printer_id"), category, result, round((time.monotonic()-started)*1000))

    async def _send_request(self, path, *, access=None, printer_id=None, payload=None, page=1, language="US"):
        if time.monotonic() < self.retry_at:
            raise CloudError("rate_limited", retry_at=self.retry_at)
        if path not in (LOGIN, PROFILE, PRINTERS, INFO, PROJECTS, PROJECT_INFO, PROPERTIES, ORDER, FILES, STORE, GCODE, workbench.REASONS, guide.FILE_DETAILS,
                        *workbench.PARAMS, UPDATE_PRINTER, UPDATE_ACE, *FILE_WRITES):
            raise ValueError("Unsupported operation")
        if path == LOGIN:
            if self.profile != "slicer" or not valid_token(access):
                raise CloudError("invalid_auth")
            args = {"json": {"access_token": access, "device_type": "pc"}}
        else:
            if not valid_token(self.token):
                raise CloudError("invalid_auth")
            args = {"params": {"id": printer_id}} if path in (INFO, PROJECT_INFO, GCODE) else {}
            if path in workbench.PARAMS:
                if not hardware.identifier(str(printer_id)):
                    raise ValueError("Invalid resource")
                args = {"params": {workbench.PARAMS[path]: printer_id}}
            if path == PROJECTS:
                args = {"params": {"page": str(page), "limit": "50"}}
            if path == UPDATE_PRINTER:
                args = {"params": payload}
            if path in (PROPERTIES, ORDER, FILES, STORE, guide.FILE_DETAILS, UPDATE_ACE, *FILE_WRITES):
                args = {"json": payload}
        try:
            async with self.session.request(
                "POST" if "json" in args else "GET",
                ROOT + path,
                headers={**self.application.headers(None if path == LOGIN else self.token, self.profile, self.device_id),
                         **({"XX-LANGUAGE": language} if path == workbench.REASONS else {})},
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=20),
                **args,
            ) as response:
                status = response.status
                if deadline := retry_deadline(status, response.headers):
                    self.retry_at = deadline
                    raise CloudError("rate_limited", status, retry_at=self.retry_at)
                if status == 401:
                    raise CloudError("invalid_auth", status)
                if status != 200:
                    raise CloudError("cannot_connect", status)
                raw = bytearray()
                async for chunk in response.content.iter_chunked(16384):
                    raw.extend(chunk)
                    if len(raw) > MAX_BYTES:
                        raise CloudError()
                body = json.loads(raw)
                if deadline := retry_deadline(status, response.headers, body):
                    self.retry_at = deadline
                    raise CloudError("rate_limited", status, body.get("code"), deadline)
        except (aiohttp.ClientError, OSError, TimeoutError, ValueError, RecursionError):
            raise CloudError() from None
        if not isinstance(body, dict):
            raise CloudError()
        code = body.get("code")
        camera_reply = (path == ORDER and isinstance(payload, dict) and payload.get("order_id") == 1001
                        and type(code) in (str, int) and str(code) in ("0", "1", "200"))
        if path == GCODE and type(code) is int and code == 0 and body.get("msg") == "No file found":
            return None  # Explicit index miss. The upload waiter alone retries this read.
        if not camera_reply and (type(code) is not int or code != 1):
            denied = code in (401, "401") or (
                path == LOGIN and type(code) is int and code == 0
                and str(body.get("msg", "")).strip().casefold() != "request error"
            )
            raise CloudError("invalid_auth" if denied else "cannot_connect", status, code)
        if path == ORDER and isinstance(payload, dict) and payload.get("order_id") in (1232, 1236, 1238, 1242, 1243, 1253, 1254, 1230, *workbench.QUERIES.values()):
            return None
        if path == ORDER and isinstance(payload, dict) and payload.get("order_id") == 1211 and "project_id" not in payload:
            return None  # Code 1 acknowledges receipt. Read actual values via MQTT or properties.
        if "data" not in body:
            raise CloudError("cannot_connect", status, code)
        return body["data"]

    async def login(self, access: str) -> None:
        data = await self._request(LOGIN, access=access)
        if data is None:
            raise CloudError("invalid_auth")
        if not isinstance(data, dict) or not valid_token(data.get("token")):
            raise CloudError()
        self.token = data["token"]

    async def identify(self, expected: str | None = None) -> None:
        data = await self._request(PROFILE)
        if data is None:
            raise CloudError("invalid_auth")
        if not isinstance(data, dict) or not str(data.get("id")).isascii() or not str(data.get("id")).isdigit():
            raise CloudError()
        account = str(data["id"])
        if expected is not None and account != expected:
            raise CloudError("wrong_account")
        self.account = account
        self.email = data.get("user_email") if isinstance(data.get("user_email"), str) else ""

    async def printers(self) -> dict[str, dict]:
        rows = await self._request(PRINTERS)
        if not isinstance(rows, list):
            raise CloudError()
        result = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("id"))
            if key.isascii() and key.isdigit() and row.get("delete") not in (1, "1", True):
                result[key] = row
        if rows and not result:
            raise CloudError()
        return result

    async def info(self, key: str) -> dict:
        row = await self._request(INFO, printer_id=key)
        if not isinstance(row, dict) or str(row.get("id")) != key:
            raise CloudError()
        return row

    async def project_page(self, page: int) -> list:
        if type(page) is not int or not 1 <= page <= 1000000:
            raise ValueError("Invalid history page")
        rows = await self._request(PROJECTS, page=page)
        if rows is None:
            return []
        if not isinstance(rows, list) or len(rows) > 50:
            raise CloudError()
        return rows

    async def projects(self, selected: set[str], *, details_for=()) -> dict[str, dict]:
        """Return the newest listed job per selected printer, as in V1."""
        rows = await self._request(PROJECTS)
        if rows is None:
            return {}
        if not isinstance(rows, list):
            raise CloudError()
        result = {}
        for row in rows:
            if not isinstance(row, dict):
                raise CloudError()
            pid = str(row.get("printer_id"))
            if pid in selected and pid not in result:
                result[pid] = {key: row[key] for key in (
                    "printer_id", "id", "print_status", "pause", "print_time", "remain_time",
                    "estimate", "estimate_seconds", "flush_volume",
                    "progress", "curr_layer", "total_layers", "gcode_name", "gcode_id", "file_id", "taskid", "img",
                    "create_time", "start_time", "end_time", "material", "material_unit", "slice_param", "delete",
                    "print_speed_pct", "fan_speed_pct", "aux_fan_speed_pct", "box_fan_level", "print_speed_mode",
                ) if key in row}
                job = result[pid]
                settings = row.get("settings")
                if isinstance(settings, str) and len(settings) <= 65536:
                    try:
                        settings = json.loads(settings)
                    except (ValueError, RecursionError):
                        settings = None
                assistant = guide.assistant({"project": row})
                assistant.update(guide.assistant(settings))
                if assistant:
                    job["assist"] = assistant
                if isinstance(settings, dict):
                    for key in ("estimate", "estimate_seconds", "curr_layer", "total_layers", "target_nozzle_temp", "target_hotbed_temp",
                                "print_speed_pct", "fan_speed_pct", "aux_fan_speed_pct", "box_fan_level"):
                        if job.get(key) is None and key in settings:
                            job[key] = settings[key]
                    inner = settings.get("settings")
                    for source, _ in RESIN.values():
                        for layer in (inner, settings):
                            if isinstance(layer, dict) and source in layer:
                                job[source] = layer[source]
                                break
        for pid, job in result.items():
            project = str(job.get("id"))
            if (pid not in details_for or str(job.get("print_status")) in ("2", "3")
                    or not project.isascii() or not project.isdigit() or len(project) > 20 or not int(project)):
                continue
            try:
                extra = await self._request(PROJECT_INFO, printer_id=project)
            except CloudError as error:
                if error.reason != "cannot_connect":
                    raise
                continue  # Preserve the independently validated list when optional details fail.
            if (not isinstance(extra, dict) or str(extra.get("id", project)) != project
                    or str(extra.get("printer_id", pid)) != pid):
                continue
            if str(extra.get("id")) == project and str(extra.get("printer_id")) == pid:
                for key in ("estimate", "estimate_seconds", "flush_volume"):
                    if extra.get(key) is not None:
                        job[key] = extra[key]
                if not job.get("img"):
                    job["img"] = extra.get("img")
                temp = extra.get("temp")
                if isinstance(temp, dict):
                    limits = temp.get("limit")
                    job["temp"] = {"limit": {k: limits[k] for k in hardware.TEMPS.values() if k in limits}
                                   if isinstance(limits, dict) else {}}
                    for key in hardware.TEMPS:
                        if temp.get(key) is not None:
                            job[key] = temp[key]
            for key in ("print_speed_mode", "print_speed_pct", "fan_speed_pct", "aux_fan_speed_pct",
                        "box_fan_level", "print_speed_model_des", "z_thick"):
                if extra.get(key) is not None:
                    job[key] = extra[key]
        return result

    async def file_page(self, page):
        rows = await self._request(FILES, payload={"page": page, "limit": files.LIMIT})
        if not isinstance(rows, list) or len(rows) > files.LIMIT:
            raise CloudError()
        return rows

    async def space(self):
        data = await self._request(STORE, payload={})
        if not isinstance(data, dict):
            raise CloudError()
        return {key: files.number(data.get(key)) for key in ("used_bytes", "total_bytes")}

    async def file_colors(self, item):
        row = await self._request(GCODE, printer_id=str(item["_gcode"]))
        if (not isinstance(row, dict) or row.get("file_id") != item["_id"]
                or row.get("gcode_id") != item["_gcode"]):
            raise CloudError()
        extra = materials.requirements(row)
        for key, value in extra.items():
            if value is not None:
                expected = item.setdefault("_requirements", {})
                if expected.get(key) not in (None, value):
                    raise ValueError
                expected[key] = value
        return files.paints(row)

    async def wait_for_project(self, file_id, item, model, valid):
        """Only retry reads after a permanent upload. Never retry a claim or print."""
        if not files.identifier(file_id):
            raise CloudError("indexing")
        gcode = None
        try:
            async with asyncio.timeout(25):
                for delay in (0, 1, 2, 3, 5, 6):
                    if delay:
                        await asyncio.sleep(delay)
                    if not valid():
                        raise ValueError
                    matches = [r for r in await self.file_page(1) if isinstance(r, dict)
                               and files.identifier(r.get("id")) == file_id]
                    if not matches:
                        continue
                    if len(matches) != 1:
                        raise ValueError
                    row, = matches
                    if (row.get("is_delete", 0) not in (0, "0", False)
                            or (row.get("old_filename") or row.get("filename")) not in (None, item["name"])
                            or row.get("size") not in (None, item["size"])):
                        raise ValueError
                    current = files.identifier(row.get("gcode_id"))
                    if not current:
                        continue
                    if gcode and gcode != current:
                        raise ValueError
                    gcode = current
                    if row.get("machine_type") or row.get("printer_names"):
                        listed = files.cloud_item(row, 1, model)
                        if not listed or listed["reason"]:
                            raise ValueError
                    if not valid():
                        raise ValueError
                    project = await self._request(GCODE, printer_id=str(gcode))
                    if project in (None, {}, []):
                        continue
                    if not isinstance(project, dict):
                        raise ValueError
                    if any(k in project and files.identifier(project[k]) != expected
                           for k, expected in (("file_id", file_id), ("gcode_id", gcode))):
                        raise ValueError
                    if not {"file_id", "gcode_id"} <= project.keys():
                        continue
                    colors = files.paints(project)
                    if item["paints"] and (len(colors) < len(item["paints"]) or any(not c["material"] for c in colors)):
                        continue
                    if len(colors) != len(item["paints"]):
                        raise ValueError
                    for a, b in zip(item["paints"], colors):
                        if (a["index"] != b["index"] or not a["material"]
                                or materials.match(a["material"], b["material"]) != "exact"
                                or a["color"] and b["color"] and a["color"] != b["color"]):
                            raise ValueError
                    if valid():
                        return
                    raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError, TimeoutError, CloudError):
            pass
        raise CloudError("indexing")

    async def remove_file(self, file_id):
        if self.profile not in ("android", "slicer") or not files.identifier(file_id):
            raise ValueError
        if await self._request(DELETE, payload={"idArr": [file_id]}) != "":
            raise CloudError()

    async def _put_file(self, target, transfer):
        # The presigned URL is itself a credential. Never pass Anycubic headers to storage.
        if not isinstance(target, str) or not target.isascii() or len(target) > 8192:
            raise CloudError()
        url = urlsplit(target)
        if (url.scheme != "https" or not url.query or url.fragment or not url.path.startswith("/")
                or not re.fullmatch(r"(?:[a-z0-9][a-z0-9.-]*\.)?s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com", url.netloc)
                or "\\" in target or any(ord(c) <= 32 for c in target)):
            raise CloudError()
        try:
            async with self.session.put(URL(target, encoded=True), data=transfer.chunks(),
                    headers={"Content-Length": str(transfer.size)}, allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=600, sock_connect=15, sock_read=90)) as response:
                if response.status not in (200, 201, 204) or transfer.sent != transfer.size:
                    raise CloudError()
        except (aiohttp.ClientError, OSError, TimeoutError, ValueError):
            raise CloudError() from None

    async def upload(self, transfer, temporary):
        """One lock and one claim. Release reservations on failure, including cancellation."""
        if self.profile not in ("android", "slicer"):
            raise CloudError("unsupported_profile")
        if not temporary:
            space = await self.space()
            if None in (space["total_bytes"], space["used_bytes"]) or space["total_bytes"] - space["used_bytes"] < transfer.size:
                raise CloudError("no_space")
        transfer.check()
        lock = await self._request(LOCK, payload={"size": transfer.size, "name": transfer.name,
                                                  "is_temp_file": int(temporary)})
        if not isinstance(lock, dict) or not (reservation := files.identifier(lock.get("id"))):
            raise CloudError()
        claimed = None
        try:
            transfer.check()
            transfer.phase = "sending"
            await transfer.put(self._put_file(lock.get("preSignUrl"), transfer))
            transfer.check()
            transfer.phase = "claiming"
            result = await self._request(CLAIM, payload={"user_lock_space_id": reservation})
            if not isinstance(result, dict) or not (claimed := files.identifier(result.get("id"))):
                raise CloudError()
        finally:
            await self._request(UNLOCK, payload={"id": reservation, "is_delete_cos": int(not claimed)})
        return claimed

    async def overview(self, pid, row):
        return workbench.overview(await self._request(workbench.HOME, printer_id=pid), pid, row)

    async def assistant_flags(self, pid):
        if not hardware.identifier(pid):
            raise ValueError
        data = await self._request(PROPERTIES, payload={"printer_id": int(pid), "properties": ["assistant_settings"]})
        if not isinstance(data, dict) or str(data.get("printer_id", pid)) != pid:
            return {}
        return guide.assistant({"assistant_settings": data.get("assistant_settings")})

    async def queue(self, pid):
        if self.profile != "slicer" or not hardware.identifier(pid):
            raise ValueError
        return await self._request(workbench.QUEUE, printer_id=pid)

    async def set_slot_profile(self, pid, payload):
        if self.profile != "slicer" or not hardware.identifier(pid):
            raise ValueError
        await self._request(ORDER, payload={"printer_id": int(pid), "order_id": 1211, "data": payload})

    async def preference(self, pid, order, data=None):
        if (self.profile != "slicer" or not hardware.identifier(pid)
                or order not in (1242, 1243, 1253, 1254) or (order == 1242) != (data is None)):
            raise ValueError
        payload = {"printer_id": int(pid), "order_id": order}
        if data is not None:
            payload["data"] = data
        await self._request(ORDER, payload=payload)

    async def parts(self, pid, task):
        if self.profile != "slicer" or not hardware.identifier(pid) or not hardware.identifier(task):
            raise ValueError
        return await self._request(guide.FILE_DETAILS, payload={"printer_id": int(pid), "taskid": task})

    async def skipped(self, pid, task):
        if self.profile != "slicer" or not hardware.identifier(pid) or not hardware.identifier(task):
            raise ValueError
        await self._request(ORDER, payload={"printer_id": int(pid), "order_id": 1236, "data": {"taskid": task}})

    async def skip(self, pid, selected):
        if self.profile != "slicer" or not hardware.identifier(pid) or not guide.part_ids(selected):
            raise ValueError
        await self._request(ORDER, payload={"printer_id": int(pid), "order_id": 1238,
                                            "data": {"objects_skip_parts": selected}})

    async def profile_choices(self, pid):
        return workbench.choices(await self._request(workbench.OPTIONS, printer_id=pid))

    async def reasons(self, language):
        rows = await self._request(workbench.REASONS, language="DE" if language == "de" else "US")
        return workbench.reason_index(rows)

    async def task_detail(self, row):
        key = str(row.get("taskid") or row.get("id"))
        if not hardware.identifier(key):
            return {}
        return workbench.task_detail(await self._request(workbench.DETAIL, printer_id=key), row)

    async def query_status(self, printer, name):
        if self.profile not in ("android", "slicer") or name not in (*workbench.QUERIES, "external"):
            raise CloudError("unsupported_profile")
        if not hardware.identifier(printer):
            raise ValueError("Invalid printer")
        payload = {"printer_id": int(printer), "order_id": 1230 if name == "external" else workbench.QUERIES[name]}
        if name == "calibration":
            payload["data"] = {}
        # A delivery acknowledgement is not proof of any device state.
        await self._request(ORDER, payload=payload)

    async def install_firmware(self, pid, unit, current, target):
        """One vendor request. The printer endpoint uses the *installed* version (V1)."""
        if (self.profile != "slicer" or not hardware.identifier(pid) or not guide.version(current)
                or not guide.version(target) or current == target or unit not in ("printer", "ace0", "ace1")):
            raise ValueError
        if unit == "printer":
            reply = await self._request(UPDATE_PRINTER, payload={"id": str(pid), "target_version": current})
            accepted = (isinstance(reply, dict) and type(reply.get("update_status")) is int
                        and reply["update_status"] == 1 and reply.get("target_version", target) == target)
        else:
            reply = await self._request(UPDATE_ACE, payload={"id": int(pid), "box_id": int(unit[-1])})
            accepted = isinstance(reply, dict) and reply.get("target_version") == target
        if not accepted:
            raise CloudError()

    async def query_lights(self, printer):
        """Slicer HTTP query. Only an MQTT response can confirm the actual state."""
        if self.profile not in ("android", "slicer"):
            raise CloudError("unsupported_profile")
        await self._request(ORDER, payload={"printer_id": int(printer), "order_id": 1232})

    async def camera_order(self, printer, legacy=False):
        if self.profile not in ("android", "slicer"):
            raise CloudError("invalid_auth")
        payload = {"printer_id": int(printer), "order_id": 1001}
        if not legacy:
            payload["shengwang_rtc_support"] = True
        return await self._request(ORDER, payload=payload)

    async def file_order(self, payload):
        if self.profile not in ("android", "slicer") or payload.get("order_id") not in (1, 101, 102, 103, 104):
            raise CloudError("unsupported_profile")
        result = await self._request(ORDER, payload=payload)
        if not isinstance(result, dict) or not result.get("msgid"):
            raise CloudError()
        return str(result["msgid"])

    async def hardware(self, key: str) -> dict:
        fields = ["head_channel_count", "hotbed_settings", "hardware_settings", "device_state", "device_status"]
        row = await self._request(PROPERTIES, payload={"printer_id": int(key), "properties": fields})
        if not isinstance(row, dict) or str(row.get("printer_id", key)) != key:
            raise CloudError()
        return {k: row[k]["value"] for k in fields if isinstance(row.get(k), dict) and "value" in row[k]}

    async def adjust(self, printer, action, value, **context):
        if self.profile not in ("android", "slicer"):
            raise CloudError("unsupported_profile")
        payload = hardware.order(printer, action, value, **context)
        result = await self._request(ORDER, payload=payload)
        if action not in hardware.PROFILES and (not isinstance(result, dict) or not result.get("msgid")):
            raise CloudError()

    async def ace_control(self, printer, action, box, args):
        if self.profile not in ("android", "slicer"):
            raise CloudError("unsupported_profile")
        result = await self._request(ORDER, payload=ace.payload(printer, action, box, args))
        if not isinstance(result, dict) or not result.get("msgid"):
            raise CloudError()

    async def control(self, action: str, printer: str, project: str):
        if self.profile == "web":
            raise CloudError("unsupported_profile")
        if action not in PRINT_ACTIONS or not all(
            v.isascii() and v.isdigit() and 0 < len(v) <= 20 and int(v) > 0 for v in (printer, project)
        ):
            raise ValueError("Invalid print command")
        # A transport failure may occur after acceptance. Never replay a command.
        result = await self._request(ORDER, payload={
            "printer_id": int(printer), "project_id": int(project), "order_id": PRINT_ACTIONS[action],
            "data": None, "ams_info": None, "settings": None,
        })
        if not isinstance(result, dict) or not result.get("msgid"):
            raise CloudError()
