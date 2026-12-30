"""Config flow and lifecycle inside isolated HA. Vendor traffic is mocked."""

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.components import frontend
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from custom_components.anyprinthub import DOMAIN, config_flow, runtime
from custom_components.anyprinthub.ca_store import CONSENT_VERSION
from custom_components.anyprinthub.cloud import Application, Cloud, CloudError

pytest_plugins = ["pytest_homeassistant_custom_component"]
pytestmark = pytest.mark.usefixtures("enable_custom_integrations")


async def start(hass):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


@pytest.fixture
def app():
    with patch.object(Application, "load", return_value=Application("fixture", "dummy", "client")), \
         patch.object(config_flow, "secure_request", return_value=True):
        yield


async def test_https_required(hass):
    with patch.object(config_flow, "secure_request", return_value=False):
        result = await start(hass)
        assert result["reason"] == "https_required"


async def test_failed_then_valid_login_and_cloud_only(hass, app):
    sample = {"account": "42", "token": "synthetic"}
    rows = {
        "1": {"id": 1, "name": "Test X", "machine_type": 20030, "device_status": 1},
        "2": {"id": 2, "name": "Test 3", "machine_type": 20021, "device_status": 2},
    }
    details = {"id": 1, "multi_color_box": [{"temp": 21, "humidity": 34, "model_id": 40002}]}
    with patch.object(config_flow, "authorize", side_effect=[CloudError("invalid_auth"), (sample, rows)]), \
         patch.object(Cloud, "identify", new_callable=AsyncMock) as identify, \
         patch.object(Cloud, "printers", return_value=rows), \
         patch.object(Cloud, "info", return_value=details), \
         patch.object(config_flow, "ensure_cache") as download, \
         patch.object(runtime, "Broker") as broker:
        form = await start(hass)
        assert form["step_id"] == "user"

        async def submit(data):
            return await hass.config_entries.flow.async_configure(form["flow_id"], data)

        failed = await submit({"access_token": "invalid"})
        assert failed["errors"]["base"] == "invalid_auth"
        assert (await submit({"access_token": "replacement"}))["step_id"] == "printers"
        assert (await submit({"printers": ["1", "2"]}))["step_id"] == "mqtt"
        download.assert_not_called()
        result = await submit({"consent": False})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        entry = result["result"]
        await hass.async_block_till_done()
        assert entry.state is config_entries.ConfigEntryState.LOADED
        assert set(entry.data) == {"account", "token", "printers"}
        assert entry.data["token"] == "synthetic"
        assert entry.options["mqtt_consent"] == 0
        registry = er.async_get(hass)
        sensors = er.async_entries_for_config_entry(registry, entry.entry_id)
        assert len(sensors) == 2
        states = {hass.states.get(row.entity_id).state: hass.states.get(row.entity_id) for row in sensors}
        assert states["online"].attributes["ace_humidity"] == 34
        assert "ace_humidity" not in states["offline"].attributes
        assert states["online"].attributes["mqtt_ready"] is False
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert identify.await_count == 2
        assert hass.data[DOMAIN]["card_registered"]
        modules = hass.data[frontend.DATA_EXTRA_MODULE_URL]
        assert list(modules.urls).count("/anyprinthub-static/anyprinthub-card.js") == 1
        active = entry.runtime_data
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert not active.listeners
        assert not hasattr(entry, "runtime_data")
        broker.assert_not_called()
        download.assert_not_called()


async def test_consent_error_and_cached_mqtt(hass, app):
    rows = {"1": {"id": 1, "name": "Test", "device_status": 2, "machine_type": 20030}}
    with patch.object(config_flow, "authorize", return_value=({"account": "42", "token": "session"}, rows)), \
         patch.object(Cloud, "identify", new_callable=AsyncMock), \
         patch.object(Cloud, "printers", return_value=rows), \
         patch.object(config_flow, "ensure_cache", side_effect=[ValueError(), {}]) as prepare, \
         patch.object(runtime, "valid_cache", return_value=b"synthetic"), \
         patch.object(runtime, "Broker") as broker:
        form = await start(hass)
        async def submit(data):
            return await hass.config_entries.flow.async_configure(form["flow_id"], data)

        await submit({"access_token": "fixture"})
        await submit({"printers": ["1"]})
        prepare.assert_not_called()
        error = await submit({"consent": True})
        assert error["errors"]["base"] == "ca_failed"
        result = await submit({"consent": True})
        entry = result["result"]
        await hass.async_block_till_done()
        assert entry.options["mqtt_consent"] == CONSENT_VERSION
        broker.return_value.start.assert_called_once()
        active = entry.runtime_data
        active._mqtt_event("subscribing")
        active._mqtt_event("ready")
        active._mqtt_event("disconnected")
        assert active.mqtt_status == "disconnected"
        assert active.cloud_status == "connected"
        assert await hass.config_entries.async_unload(entry.entry_id)
        broker.return_value.stop.assert_called_once()
        active._mqtt_event("ready")
        assert active.mqtt_status == "disconnected"
        assert prepare.call_count == 2

async def test_auth_retry_without_retaining_password(hass, app):
    rows = {"8": {"name": "Test"}}

    async def exchange(client, access):
        if access == "bad":
            raise CloudError("invalid_auth")
        client.token = "session"

    async def profile(client, expected=None):
        client.account = "42"

    with (
        patch.object(Cloud, "login", exchange),
        patch.object(Cloud, "identify", profile),
        patch.object(Cloud, "printers", return_value=rows),
        patch.object(config_flow, "async_password_login", return_value="replacement") as login,
    ):
        result = await start(hass)
        flow_id = result["flow_id"]
        failed = await hass.config_entries.flow.async_configure(flow_id, {"access_token": "bad"})
        assert failed["errors"]["base"] == "invalid_auth"
        result = await hass.config_entries.flow.async_configure(
            flow_id, {"email": "test@example.invalid", "password": "transient"}
        )
        assert result["step_id"] == "printers"
        assert login.call_args.args[0].closed
        await hass.config_entries.flow.async_configure(flow_id, {"printers": ["8"]})
        result = await hass.config_entries.flow.async_configure(flow_id, {"consent": False})
        entry = result["result"]
        await hass.async_block_till_done()
        assert entry.data == {"account": "42", "token": "session", "printers": ["8"]}
        assert entry.state is config_entries.ConfigEntryState.LOADED
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_ca_unavailable_does_not_break_cloud(hass, app):
    rows = {"1": {"name": "Test", "device_status": 2}}
    with (
        patch.object(config_flow, "authorize", return_value=({"account": "42", "token": "session"}, rows)),
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows),
        patch.object(config_flow, "ensure_cache", return_value={}) as fetch,
        patch.object(runtime, "valid_cache", side_effect=ValueError),
        patch.object(runtime, "Broker") as broker,
    ):
        flow_id = (await start(hass))["flow_id"]
        await hass.config_entries.flow.async_configure(flow_id, {"access_token": "fixture"})
        await hass.config_entries.flow.async_configure(flow_id, {"printers": ["1"]})
        result = await hass.config_entries.flow.async_configure(flow_id, {"consent": True})
        entry = result["result"]
        await hass.async_block_till_done()
        assert entry.runtime_data.cloud_status == "connected"
        assert entry.runtime_data.mqtt_status == "certificate_error"
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.runtime_data.cloud_status == "connected"
        fetch.assert_called_once()
        broker.assert_not_called()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_missing_application_never_asks_for_credentials(hass):
    with (
        patch.object(config_flow, "secure_request", return_value=True),
        patch.object(Application, "load", side_effect=CloudError("application_missing")),
        patch.object(config_flow, "authorize") as authorize,
    ):
        result = await start(hass)
        assert result["reason"] == "application_missing"
        authorize.assert_not_called()


async def test_reauth_preserves_selection_and_options(hass, app):
    rows = {"1": {"name": "First", "device_status": 2}, "2": {"name": "Second", "device_status": 2}}
    with (
        patch.object(config_flow, "authorize", side_effect=[
            ({"account": "42", "token": "first"}, rows),
            CloudError("wrong_account"),
            ({"account": "42", "token": "second"}, rows),
        ]),
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows),
        patch.object(config_flow, "ensure_cache", return_value={}) as fetch,
        patch.object(runtime, "valid_cache", return_value=None),
    ):
        flow = (await start(hass))["flow_id"]
        await hass.config_entries.flow.async_configure(flow, {"access_token": "fixture"})
        await hass.config_entries.flow.async_configure(flow, {"printers": ["2"]})
        result = await hass.config_entries.flow.async_configure(flow, {"consent": False})
        entry = result["result"]
        await hass.async_block_till_done()
        options = await hass.config_entries.options.async_init(entry.entry_id)
        assert options["step_id"] == "mqtt"
        await hass.config_entries.options.async_configure(options["flow_id"], {"consent": True})
        await hass.async_block_till_done()
        assert entry.options["mqtt_consent"] == CONSENT_VERSION
        entry.async_start_reauth(hass)
        await hass.async_block_till_done()
        flow, = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        wrong = await hass.config_entries.flow.async_configure(flow["flow_id"], {"access_token": "other"})
        assert wrong["errors"]["base"] == "wrong_account"
        assert entry.data["token"] == "first"
        done = await hass.config_entries.flow.async_configure(flow["flow_id"], {"access_token": "valid"})
        assert done["reason"] == "reauth_successful"
        await hass.async_block_till_done()
        assert entry.data == {"account": "42", "token": "second", "printers": ["2"]}
        assert entry.options["mqtt_consent"] == CONSENT_VERSION
        fetch.assert_called_once()
        assert await hass.config_entries.async_unload(entry.entry_id)
