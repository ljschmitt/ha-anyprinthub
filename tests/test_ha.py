"""Exercise the actual HA flow, registry, subscriptions and unload with no hardware."""

import pytest
from homeassistant import config_entries
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.anyprinthub import DOMAIN
from custom_components.anyprinthub.observer import SOURCE

pytest_plugins = ["pytest_homeassistant_custom_component"]
pytestmark = pytest.mark.usefixtures("enable_custom_integrations")


async def start(hass):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def test_empty_instance(hass):
    result = await start(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_printers"


async def test_read_only_flow(hass):
    source = MockConfigEntry(domain=SOURCE)
    source.add_to_hass(hass)
    registry = er.async_get(hass)

    def add(device, key, value, domain="sensor"):
        row = registry.async_get_or_create(
            domain, SOURCE, f"{device.name}-{key}", device_id=device.id,
            config_entry=source, translation_key=key,
        )
        hass.states.async_set(row.entity_id, value, {"private_field": "ignored"})
        return row.entity_id

    devices = [
        dr.async_get(hass).async_get_or_create(
            config_entry_id=source.entry_id, identifiers={(SOURCE, name)}, name=name
        )
        for name in ("Test X", "Test 3")
    ]
    first, second = devices
    online = add(first, "printer_online", "on", "binary_sensor")
    add(second, "printer_online", "off", "binary_sensor")
    add(second, "ace_humidity", "91")
    add(first, "job_progress", "0")
    add(first, "job_name", "private")
    await hass.async_block_till_done()
    form = await start(hass)
    assert form["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"], {"device_id": first.id}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert entry.data == {"device_id": first.id}
    summary, = er.async_entries_for_config_entry(registry, entry.entry_id)
    status = summary.entity_id
    assert hass.states.get(status).state == "online"
    attrs = hass.states.get(status).attributes
    assert attrs["progress"] == 0
    assert not {"ace_humidity", "job_name", "private_field"} & attrs.keys()

    another = await start(hass)
    duplicate = await hass.config_entries.flow.async_configure(
        another["flow_id"], {"device_id": first.id}
    )
    assert duplicate["reason"] == "already_configured"

    humidity = add(first, "ace_humidity", "37")
    await hass.async_block_till_done()
    assert hass.states.get(status).attributes["ace_humidity"] == 37
    renamed = "sensor.renamed_humidity"
    registry.async_update_entity(humidity, new_entity_id=renamed)
    await hass.async_block_till_done()
    hass.states.async_set(renamed, "42")
    await hass.async_block_till_done()
    assert hass.states.get(status).attributes["ace_humidity"] == 42
    hass.states.async_set(online, "off")
    await hass.async_block_till_done()
    assert hass.states.get(status).state == "offline"
    assert "progress" not in hass.states.get(status).attributes
    hass.states.async_remove(online)
    await hass.async_block_till_done()
    assert hass.states.get(status).state == STATE_UNAVAILABLE

    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.states.async_set(online, "on")
    await hass.async_block_till_done()
    assert hass.states.get(status).state == STATE_UNAVAILABLE
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(status).state == "online"
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get(online) is not None
    assert hass.states.get(online).state == "on"
    assert registry.async_get(status) is None
