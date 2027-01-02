"""Short-lived, receive-only camera sessions. Never persist or log provider replies."""

import asyncio
import base64
import hashlib
import hmac
import json
import re
from datetime import UTC, datetime
from urllib.parse import quote
from uuid import uuid4

from .models import KOBRA_2_MAX


def support(profile, values):
    """Distinguish a reported camera from a protocol capability."""
    model = profile.model
    present = getattr(values.get("peripheral_camera"), "value", None)
    if not model.label or model.conflict or model.observation_only or present == "off":
        return None
    flag = {"fdm": 22, "resin": 7}.get(model.technology)
    if not flag or (profile.functions is not None and flag not in profile.functions):
        return None
    legacy = model.number == KOBRA_2_MAX
    if profile.functions is None and not legacy and present != "on":
        return None
    return {"detected": present == "on", "legacy": legacy}


def _text(data, key):
    value = data[key]
    if not isinstance(value, str) or not value.strip() or len(value) > 8192 or not value.isprintable():
        raise ValueError
    return value


def _uid(value):
    if type(value) not in (int, str) or not re.fullmatch(r"[0-9]{1,10}", str(value)) or int(value) >= 2**32:
        raise ValueError
    return int(value)


async def prepare(client, data, legacy, channel):
    if not isinstance(data, dict):
        raise ValueError
    if "shengwang" in data:
        info = data["shengwang"]
        view = {key: _text(info, key) for key in (
            "appid", "channel", "rtc_token", "encryption_key", "encryption_mode", "encryption_kdf_salt"
        )}
        if len(base64.b64decode(view["encryption_kdf_salt"], validate=True)) != 32:
            raise ValueError
        view["client_uid"] = _uid(info["client_uid"])
        device = data.get("shengwang_device")
        if isinstance(device, dict) and device.get("uid") is not None:
            view["printer_uid"] = _uid(device["uid"])
        return dict(view, transport="agora")
    if not legacy:
        raise ValueError
    if "token" not in data:
        # Offer a separate, explicit legacy attempt. Never silently send a second order.
        return {"transport": "legacy_required"}
    return await _kinesis(client, data["token"], channel)


class _Signer:
    """AWS SigV4 limited to Kinesis Video control requests and a one-minute viewer URL."""

    def __init__(self, token):
        region = _text(token, "region")
        if not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-[0-9]", region):
            raise ValueError
        self.region = region
        self.access = _text(token, "tmpSecretId")
        self.session = _text(token, "sessionToken")
        self.stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        parts = (self.stamp[:8], region, "kinesisvideo", "aws4_request")
        self.scope = "/".join(parts)
        self.key = ("AWS4" + _text(token, "tmpSecretKey")).encode()
        for part in parts:
            self.key = hmac.digest(self.key, part.encode(), "sha256")

    def sign(self, method, path, query, headers, body):
        names = ";".join(sorted(headers))
        canonical = "".join(f"{name}:{headers[name]}\n" for name in sorted(headers))
        request = "\n".join((method, path, query, canonical, names, hashlib.sha256(body).hexdigest()))
        value = "\n".join(("AWS4-HMAC-SHA256", self.stamp, self.scope, hashlib.sha256(request.encode()).hexdigest()))
        return hmac.digest(self.key, value.encode(), "sha256").hex()

    async def post(self, client, host, path, payload):
        body = json.dumps(payload, separators=(",", ":")).encode()
        headers = {"host": host, "content-type": "application/json", "x-amz-date": self.stamp,
                   "x-amz-security-token": self.session}
        signed = ";".join(sorted(headers))
        signature = self.sign("POST", path, "", headers, body)
        headers["authorization"] = (f"AWS4-HMAC-SHA256 Credential={self.access}/{self.scope}, "
                                    f"SignedHeaders={signed}, Signature={signature}")
        async with asyncio.timeout(8), client.post(
            f"https://{host}{path}", data=body, headers=headers, allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise ValueError
            raw = bytearray()
            async for chunk in response.content.iter_chunked(8192):
                raw.extend(chunk)
                if len(raw) > 131072:
                    raise ValueError
            return json.loads(raw)

    def viewer(self, host, arn):
        params = {"X-Amz-Algorithm": "AWS4-HMAC-SHA256", "X-Amz-ChannelARN": arn,
                  "X-Amz-ClientId": uuid4().hex, "X-Amz-Credential": f"{self.access}/{self.scope}",
                  "X-Amz-Date": self.stamp, "X-Amz-Expires": "60", "X-Amz-Security-Token": self.session,
                  "X-Amz-SignedHeaders": "host"}
        query = "&".join(f"{key}={quote(value, safe='')}" for key, value in sorted(params.items()))
        signature = self.sign("GET", "/", query, {"host": host}, b"")
        return f"wss://{host}/?{query}&X-Amz-Signature={signature}"


async def _kinesis(client, token, channel):
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,256}", channel):
        raise ValueError
    signer = _Signer(token)
    domain = f"kinesisvideo.{signer.region}.amazonaws.com"
    info = await signer.post(client, domain, "/describeSignalingChannel", {"ChannelName": channel})
    arn = _text(info["ChannelInfo"], "ChannelARN")
    endpoints = await signer.post(client, domain, "/getSignalingChannelEndpoint", {
        "ChannelARN": arn, "SingleMasterChannelEndpointConfiguration": {
            "Protocols": ["WSS", "HTTPS"], "Role": "VIEWER",
        },
    })
    urls = {item["Protocol"]: item["ResourceEndpoint"] for item in endpoints["ResourceEndpointList"]}

    def endpoint(scheme):
        match = re.fullmatch(scheme + r"://((?:[a-z0-9-]+\.)+" + re.escape(domain) + r")/?", urls[scheme.upper()])
        if not match:
            raise ValueError
        return match[1]

    https, wss = endpoint("https"), endpoint("wss")
    ice = await signer.post(client, https, "/v1/get-ice-server-config", {"ChannelARN": arn})
    servers = [{"urls": f"stun:stun.{domain}:443"}]
    for item in ice.get("IceServerList", []):
        urls = item["Uris"]
        if not isinstance(urls, list) or not urls or not all(
            re.fullmatch(r"turns?:(?:[a-z0-9-]+\.)+amazonaws\.com:\d{1,5}(?:\?transport=(?:tcp|udp))?", url)
            for url in urls
        ):
            raise ValueError
        servers.append({"urls": urls, "username": _text(item, "Username"), "credential": _text(item, "Password")})
    return {"transport": "kinesis", "signaling_url": _Signer(token).viewer(wss, arn), "ice_servers": servers}
