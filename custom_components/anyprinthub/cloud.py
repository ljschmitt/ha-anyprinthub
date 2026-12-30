"""Read-only printer API. Application credentials are supplied by the operator."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import aiohttp

ROOT = "https://cloud-universe.anycubic.com/p/p/workbench/api"
LOGIN = "/v3/public/loginWithAccessToken"
PROFILE = "/user/profile/userInfo"
PRINTERS = "/work/printer/getPrinters"
INFO = "/v2/printer/info"
MAX_BYTES = 2 * 1024 * 1024


class CloudError(Exception):
    """Fixed errors only. Never include request or response content."""

    def __init__(self, reason="cannot_connect", status=None, code=None, retry_at=0):
        self.retry_at = retry_at
        self.reason = reason
        self.status = status
        self.code = code if type(code) is int and abs(code) < 10**9 else None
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
            if directory.is_symlink() or path.is_symlink() or path.stat().st_size > 8192:
                raise ValueError
            values = json.loads(path.read_text(encoding="utf-8-sig"))
            result = cls(values["app_id"], values["app_secret"], values.get("client_id"))
            fields = [result.app_id, result.app_secret]
            if result.client_id is not None:
                fields.append(result.client_id)
            if not all(isinstance(v, str) and 0 < len(v) <= 1024 and v.strip() == v for v in fields):
                raise ValueError
            return result
        except (OSError, KeyError, TypeError, ValueError):
            raise CloudError("application_missing") from None

    def headers(self, session_token: str | None) -> dict[str, str]:
        nonce = str(uuid4())
        timestamp = str(time.time_ns() // 1_000_000)
        version = "V3.0.0"
        # Wire format required by the existing Anycubic API.
        material = f"{self.app_id}{timestamp}{version}{self.app_secret}{nonce}{self.app_id}"
        headers = {
            "User-Agent": f"{aiohttp.http.SERVER_SOFTWARE} AnyPrintHub/2",
            "Xx-Device-Type": "pcf",
            "Xx-Is-Cn": "1",
            "Xx-Nonce": nonce,
            "Xx-Timestamp": timestamp,
            "Xx-Version": version,
            "Xx-Signature": hashlib.md5(material.encode()).hexdigest(),
            "XX-LANGUAGE": "US",
            "Content-Type": "application/json",
        }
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
    retry_at: float = field(default=0, init=False)

    async def _request(self, path, *, access=None, printer_id=None):
        if time.monotonic() < self.retry_at:
            raise CloudError("rate_limited")
        if path not in (LOGIN, PROFILE, PRINTERS, INFO):
            raise ValueError("Unsupported operation")
        if path == LOGIN:
            if not valid_token(access):
                raise CloudError("invalid_auth")
            args = {"json": {"access_token": access, "device_type": "pc"}}
        else:
            if not valid_token(self.token):
                raise CloudError("invalid_auth")
            args = {"params": {"id": printer_id}} if path == INFO else {}
        try:
            async with self.session.request(
                "POST" if path == LOGIN else "GET",
                ROOT + path,
                headers=self.application.headers(None if path == LOGIN else self.token),
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=20),
                **args,
            ) as response:
                status = response.status
                if status == 429:
                    delay = response.headers.get("Retry-After", "")
                    seconds = int(delay) if delay.isascii() and delay.isdigit() and len(delay) < 9 else 300
                    self.retry_at = time.monotonic() + max(30, seconds)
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
        except (aiohttp.ClientError, OSError, TimeoutError, ValueError, RecursionError):
            raise CloudError() from None
        if not isinstance(body, dict):
            raise CloudError()
        code = body.get("code")
        if type(code) is not int or code != 1:
            if code == 429:
                self.retry_at = time.monotonic() + 300
                raise CloudError("rate_limited", status, code, self.retry_at)
            denied = code == 401 or (path == LOGIN and code == 0)
            raise CloudError("invalid_auth" if denied else "cannot_connect", status, code)
        return body.get("data")

    async def login(self, access: str) -> None:
        data = await self._request(LOGIN, access=access)
        if not isinstance(data, dict) or not valid_token(data.get("token")):
            raise CloudError("invalid_auth")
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
