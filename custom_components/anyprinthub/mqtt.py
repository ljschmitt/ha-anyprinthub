"""One opt-in telemetry worker per account. Printer orders use authenticated HTTPS."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import ssl
import threading
import time

import paho.mqtt.client as mqtt
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from . import ca_store, files
from .connection import MqttSession, Phase
from .models import model_number
from .telemetry import report

ROOT = "anycubic/anycubicCloud/v1"
MIN_DELAY = 30
MAX_DELAY = 300

# Only fixed protocol labels may leave the worker. Never use payload text as a counter key.
_TYPES = frozenset({
    "print", "status", "lastWill", "info", "multiColorBox", "extfilbox", "properties",
    "tempature", "fan", "peripherie", "light", "file", "video", "ota", "calibration", "extrudeControl",
})
MESSAGE_KINDS = _TYPES | {"status/workReport", "onlineReport", "ack", "other", "invalid", "oversize"}


def _message_kind(body):
    kind = body.get("type")
    if kind == "status" and body.get("action") == "workReport":
        return "status/workReport"
    if body.get("action") == "onlineReport":
        return "onlineReport"
    if "msgid" in body and not any(body.get(k) for k in ("type", "action", "state", "data")):
        return "ack"
    return kind if isinstance(kind, str) and kind in _TYPES else "other"


def _digest(value):
    return hashlib.md5(value.encode()).hexdigest()


def make_client(email: str, token: str, pem: bytes, profile="slicer"):
    if profile not in {"slicer", "android"}:
        raise ValueError("Unsupported MQTT profile")
    if not email or "|" in email or ca_store.certificate(pem) != pem:
        raise ValueError("Invalid MQTT credentials or CA")
    public_key = x509.load_pem_x509_certificate(pem).public_key()
    if not isinstance(public_key, rsa.RSAPublicKey):
        raise TypeError("Unexpected CA key type")
    context = ca_store.mqtt_tls_context()
    context.load_verify_locations(cadata=pem.decode("ascii"))
    if profile == "android":
        import bcrypt

        app = "app"
        client_id = _digest(email)
        encrypted = bcrypt.hashpw(_digest(token).encode(), bcrypt.gensalt()).decode()
    else:
        app = "pcf"
        client_id = _digest(email + app)
        encrypted = base64.b64encode(public_key.encrypt(token.encode(), padding.PKCS1v15())).decode()
    proof = _digest(client_id + encrypted + client_id)
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
        protocol=mqtt.MQTTv311, reconnect_on_failure=False,
    )
    client.connect_timeout = ca_store.MQTT_CONNECT_TIMEOUT
    client.tls_set_context(context)
    client.username_pw_set(f"user|{app}|{email}|{proof}", encrypted)
    return client


def routes(printers):
    result = {}
    for pid, row in printers.items():
        kind, key = model_number(row.get("machine_type")), row.get("key")
        if not (kind.isascii() and kind.isdigit() and isinstance(key, str)
                and re.fullmatch(r"[a-zA-Z0-9._:-]{1,256}", key)):
            continue
        if (kind, key) in result:
            raise ValueError("Ambiguous printer routing")
        result[kind, key] = pid
    return result


class Broker:
    def __init__(self, printers, email, token, pem, emit, *, account=None, profile="slicer"):
        self.routes = routes(printers)
        self._codecs = {pid: row.get("codec", str(row.get("machine_type", ""))) for pid, row in printers.items()}
        if account is not None and not (account.isascii() and account.isdigit()):
            raise ValueError("Invalid MQTT account")
        self._account_topics = tuple(
            f"{ROOT}/server/app/{account}/{_digest(account)}/{kind}/report"
            for kind in ("slice", "fdmslice")
        ) if account else ()
        self._credentials = (email, token, pem, profile)
        self._emit = emit
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="AnyPrintHub", daemon=True)
        self.session = MqttSession()
        self._last_code = None
        self._ready_since = None

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()

    def join(self):
        if self._thread.ident is not None:
            self._thread.join(timeout=ca_store.MQTT_CONNECT_TIMEOUT + 2)

    def message(self, client, userdata, message):
        if not self.session.ready or self._stop.is_set():
            return
        if message.topic in self._account_topics:
            if len(message.payload) > 262144:
                return
            try:
                body = json.loads(message.payload)
            except (ValueError, RecursionError):
                return
            if isinstance(body, dict) and body.get("code", 200) in (1, 200):
                self._emit("slice_report")
            return
        parts = message.topic.split("/")
        if len(parts) < 8 or "/".join(parts[:3]) != ROOT:
            return
        if parts[3:5] != ["printer", "app"] and (not parts[3] or parts[4] != "public"):
            return
        pid = self.routes.get((parts[5], parts[6]))
        if pid is None:
            return
        if len(message.payload) > 262144:
            self._emit("message", pid, None, "oversize")
            return
        try:
            body = json.loads(message.payload)
            kind = _message_kind(body) if isinstance(body, dict) else "invalid"
            if isinstance(body, dict) and body.get("type") == "aiSettings":
                if (body.get("action") == "query" and type(body.get("code")) is int and body["code"] in (0, 200)
                        and not getattr(message, "retain", False) and isinstance(body.get("data"), dict)):
                    self._emit("ai", pid, body["data"].get("ai_settings"), "other")
                return
            if isinstance(body, dict) and body.get("type") == "skip":
                if (body.get("action") == "query_obj" and body.get("code") in (0, 200)
                        and not getattr(message, "retain", False) and isinstance(body.get("data"), dict)):
                    self._emit("skip", pid, body["data"], "other")
                return
            if kind == "ota" and len(parts) == 11 and isinstance(body.get("data"), dict):
                if parts[9] not in ("0", "1") or str(body["data"].get("box_id", parts[9])) != parts[9]:
                    return
                body["data"]["box_id"] = int(parts[9])
            if kind == "file" and not getattr(message, "retain", False):
                if deleted := files.delete_report(body):
                    self._emit("deleted", pid, deleted, kind)
                    return
                if listing := files.directory_report(body):
                    self._emit("files", pid, listing, kind)
                    return
            if kind == "print" and body.get("action") == "tip" and getattr(message, "retain", False):
                return
            if kind in ("ota", "properties", "light", "peripherie", "fan", "tempature", "video", "calibration", "extrudeControl") and getattr(message, "retain", False):
                self._emit("message", pid, None, kind)
                return
            values = report(body, self._codecs[pid]) if isinstance(body, dict) else None
        except (ValueError, TypeError, RecursionError, OverflowError):
            kind, values = "invalid", None
        self._emit("report" if values else "message", pid, values or None, kind)

    def _attempt(self, client):
        session = self.session
        generation = session.begin()
        self._last_code = None
        self._ready_since = None
        self._emit("connecting")
        deadline = time.monotonic() + 30

        def connected(client, userdata, flags, reason, properties):
            if self._stop.is_set() or session is not self.session or session.phase != Phase.CONNECTING:
                return
            if reason.is_failure:
                self._last_code = reason.value
                self.session.connected(generation, accepted=False, subscriptions=set())
                return
            topics = [
                (f"{ROOT}/{prefix}/{model}/{key}/#", 0)
                for model, key in self.routes
                for prefix in ("printer/app", "+/public")
            ]
            topics.extend((topic, 0) for topic in self._account_topics)
            rc, mid = client.subscribe(topics)
            self.session.connected(generation, accepted=rc == 0, subscriptions={mid} if mid else set())
            if self.session.phase == Phase.SUBSCRIBING:
                self._emit("subscribing")

        def subscribed(client, userdata, mid, reasons, properties):
            if self._stop.is_set() or session is not self.session or session.phase != Phase.SUBSCRIBING:
                return
            expected = 2 * len(self.routes) + len(self._account_topics)
            accepted = len(reasons) == expected and all(not r.is_failure for r in reasons)
            self._last_code = next((r.value for r in reasons if r.is_failure), None)
            self.session.acknowledged(generation, mid, accepted=accepted)
            if self.session.ready:
                self._ready_since = time.monotonic()
                self._emit("ready")

        def received(client, userdata, message):
            if session is self.session:
                self.message(client, userdata, message)

        client.on_connect = connected
        client.on_subscribe = subscribed
        client.on_message = received
        client.connect(ca_store.MQTT_HOST, ca_store.MQTT_PORT, keepalive=60)
        while not self._stop.is_set():
            rc = client.loop(timeout=1)
            if self.session.phase is Phase.REFUSED:
                # Server unavailable, busy, shutting down or rate-limiting. Never replay a
                # rejected login or permission failure with unchanged credentials.
                if self._last_code in (3, 136, 137, 139, 159):
                    return "disconnected"
                return "refused"
            if rc != mqtt.MQTT_ERR_SUCCESS:
                return "disconnected"
            if not self.session.ready and time.monotonic() >= deadline:
                return "timeout"
        return "stopped"

    def _run(self):
        if not self.routes:
            self._emit("unavailable")
            return
        delay = MIN_DELAY
        while not self._stop.is_set():
            client = None
            try:
                client = make_client(*self._credentials)
                outcome = self._attempt(client)
            except ssl.SSLCertVerificationError:
                outcome = "certificate_error"
            except ssl.SSLError as error:
                outcome = "tls_rejected" if ca_store.tls_rejected(error) else "tls_failed"
            except (TypeError, ValueError):
                outcome = "credentials_error"
            except (OSError, RuntimeError):
                outcome = "disconnected"
            finally:
                if client is not None:
                    try:
                        client.disconnect()
                    except (OSError, RuntimeError):
                        pass
                # A briefly successful subscription must not defeat the backoff on a flapping link.
                if self.session.ready and self._ready_since is not None and time.monotonic() - self._ready_since >= 60:
                    delay = MIN_DELAY
                self.session = MqttSession()
            if self._stop.is_set():
                return
            if outcome == "refused":
                self._emit(outcome, None, self._last_code)
            elif outcome in {"disconnected", "timeout", "tls_rejected", "tls_failed"}:
                self._emit(outcome, None, time.monotonic() + delay)
            else:
                self._emit(outcome)
            if outcome in {"refused", "certificate_error", "credentials_error"}:
                return
            if self._stop.wait(delay):
                return
            delay = min(delay * 2, MAX_DELAY)
