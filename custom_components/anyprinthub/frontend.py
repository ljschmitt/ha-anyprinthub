"""Register the bundled card once for this Home Assistant instance."""

import asyncio
from pathlib import Path

import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import frontend, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.helpers import config_validation as cv, entity_registry as er

from . import DOMAIN
from .cloud import CloudError
from .history import recent_jobs

URL = "/anyprinthub-static/anyprinthub-card.js"


async def register_card(hass):
    shared = hass.data.setdefault(DOMAIN, {})
    async with shared.setdefault("card_lock", asyncio.Lock()):
        if shared.get("card_registered"):
            return
        path = Path(__file__).with_name("anyprinthub-card.js")
        await hass.http.async_register_static_paths(
            [StaticPathConfig(URL, str(path), cache_headers=False)]
        )
        frontend.add_extra_js_url(hass, URL)
        websocket_api.async_register_command(hass, websocket_history)
        shared["card_registered"] = True


@websocket_api.websocket_command({
    vol.Required("type"): "anyprinthub/history",
    vol.Required("entity_id"): cv.entity_id,
    vol.Optional("page", default=1): vol.All(int, vol.Range(min=1, max=5)),
})
@websocket_api.async_response
async def websocket_history(hass, connection, msg):
    """Bind the request to an accessible, loaded V2 status entity."""
    entity_id = msg["entity_id"]
    registry = er.async_get(hass)
    row = registry.async_get(entity_id)
    entry = hass.config_entries.async_get_entry(row.config_entry_id) if row and row.config_entry_id else None
    runtime = getattr(entry, "runtime_data", None)
    if (type(msg["page"]) is not int or not runtime or entry.domain != DOMAIN or row.platform != DOMAIN or row.domain != "sensor"
            or not hass.states.get(entity_id)
            or not connection.user.permissions.check_entity(entity_id, POLICY_READ)):
        connection.send_error(msg["id"], "not_found", "Printer unavailable")
        return
    pid = next((p for p in entry.data["printers"]
                if row.unique_id == f"{entry.entry_id}_{p}_printer_status"), None)
    if pid is None:
        connection.send_error(msg["id"], "not_found", "Printer unavailable")
        return
    try:
        data = await recent_jobs(runtime, pid, msg["page"])
    except CloudError:
        connection.send_error(msg["id"], "unavailable", "History unavailable")
        return
    if (runtime._closed or registry.async_get(entity_id) is not row
            or not connection.user.permissions.check_entity(entity_id, POLICY_READ)):
        connection.send_error(msg["id"], "not_found", "Printer unavailable")
        return
    connection.send_result(msg["id"], data)
