"""HA diagnostics. Only connection categories, timings and bounded status codes."""

from datetime import datetime

from . import cooldowns
from .runtime import _utc

_CLOUD = {"starting", "connected", "partial", "invalid_auth", "wrong_account", "cannot_connect", "rate_limited"}
_MQTT = {
    "disabled", "idle", "connecting", "subscribing", "ready", "disconnected", "refused",
    "unavailable", "timeout", "certificate_error", "credentials_error", "tls_rejected", "tls_failed",
}


def _time(value):
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo:
                return stamp.isoformat(timespec="seconds")
        except ValueError:
            pass
    return None


async def async_get_config_entry_diagnostics(hass, entry):
    """Do not serialize the entry, printer mappings, cloud responses or MQTT topics."""
    runtime = getattr(entry, "runtime_data", None)
    if runtime is None or runtime._closed:
        deadline = cooldowns(hass).get(entry.entry_id)
        if deadline:
            return {"cloud_status": "rate_limited", "retry_after": _utc(deadline)}
        return {"cloud_status": "not_loaded"}

    details = runtime.connection_details(None)
    details["last_slice_report"] = runtime.last_slice_report
    result = {}
    if details.get("cloud_poll_interval") in (30, 60):
        result["cloud_poll_interval"] = details["cloud_poll_interval"]
    for key, allowed in (
        ("cloud_status", _CLOUD), ("mqtt_status", _MQTT),
        ("last_error_source", {"cloud", "mqtt"}), ("last_error", _CLOUD | _MQTT),
    ):
        value = details.get(key)
        if isinstance(value, str) and value in allowed:
            result[key] = value
    for key in ("last_cloud_success", "next_cloud_poll", "mqtt_retry_at", "last_error_at", "last_slice_report"):
        if stamp := _time(details.get(key)):
            result[key] = stamp
    for key, code, low, high in (
        ("http_status", runtime.last_http_status, 100, 599),
        ("mqtt_code", runtime.mqtt_code, 0, 255),
    ):
        if type(code) is int and low <= code <= high:
            result[key] = code
    result["printers"] = [
        {**runtime.printer_traffic(pid, breakdown=True),
         "device_profile": runtime.snapshot(pid)[1]["device_profile"]}
        for pid in entry.data["printers"]
    ]
    return result
