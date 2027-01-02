"""Config flow and lifecycle inside isolated HA. Vendor traffic is mocked."""

import asyncio
import json
import ssl
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.components import frontend
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.anyprinthub import DOMAIN, cloud, config_flow, runtime
from custom_components.anyprinthub.ca_store import CONSENT_VERSION
from custom_components.anyprinthub.cloud import Application, Cloud, CloudError
from custom_components.anyprinthub.diagnostics import async_get_config_entry_diagnostics
from custom_components.anyprinthub.snapshot import Reading
from custom_components.anyprinthub.telemetry import report

pytest_plugins = ["pytest_homeassistant_custom_component"]
pytestmark = pytest.mark.usefixtures("enable_custom_integrations")


async def start(hass):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


@pytest.fixture(autouse=True)
def optional_workbench():
    with (patch.object(Cloud, "assistant_flags", return_value={}),
          patch.object(Cloud, "overview", return_value={}),
          patch.object(Cloud, "profile_choices", return_value={}),
          patch.object(Cloud, "task_detail", return_value={})):
        yield


@pytest.fixture(autouse=True)
def local_history(tmp_path):
    with patch("custom_components.anyprinthub.archive.database_path",
               return_value=tmp_path / "anyprinthub" / "history.sqlite3"):
        yield


@pytest.fixture
def app():
    with patch.object(Application, "load", return_value=Application("fixture", "dummy", "client")), \
         patch.object(config_flow, "secure_request", return_value=True):
        yield


async def test_https_required(hass):
    with patch.object(config_flow, "secure_request", return_value=False):
        result = await start(hass)
        assert result["reason"] == "https_required"


@pytest.mark.parametrize("profile", ["web", "android"])
async def test_own_session_without_exchange(hass, app, profile):
    async def identify(client, expected=None):
        assert client.token == "session" and client.profile == profile
        client.account = "42"

    with (
        patch.object(Cloud, "identify", identify),
        patch.object(Cloud, "login", new_callable=AsyncMock) as login,
        patch.object(Cloud, "printers", return_value={"1": {"name": "Fixture"}}),
        patch.object(runtime, "Broker") as broker,
    ):
        flow = hass.config_entries.flow
        fid = (await start(hass))["flow_id"]
        data = {"profile": profile, "access_token": "session"}
        invalid = await flow.async_configure(fid, {**data, "remember_access": True})
        assert invalid["errors"]["base"] == "session_only"
        if profile == "android":
            invalid = await flow.async_configure(fid, data)
            assert invalid["errors"]["base"] == "device_id_required"
            data["device_id"] = "fixture-phone"
        assert (await flow.async_configure(fid, data))["step_id"] == "printers"
        result = await flow.async_configure(fid, {"printers": ["1"]})
        if profile == "android":
            assert result["step_id"] == "mqtt"
            result = await flow.async_configure(fid, {"consent": False})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        entry = result["result"]
        assert entry.data.get("device_id") == data.get("device_id")
        assert entry.data["profile"] == profile and "renewal_access" not in entry.data
        assert entry.state is config_entries.ConfigEntryState.LOADED
        if profile == "web":
            options = await hass.config_entries.options.async_init(entry.entry_id)
            assert options["reason"] == "cloud_only"
        login.assert_not_awaited()
        broker.assert_not_called()
        await hass.config_entries.async_unload(entry.entry_id)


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
         patch.object(Cloud, "hardware", return_value={}), \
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
        entities = er.async_entries_for_config_entry(registry, entry.entry_id)
        sensors = [row for row in entities if row.domain == "sensor"]
        buttons = [row for row in entities if row.domain == "button"]
        refreshing = [row for row in buttons if row.translation_key == "request_file_list_cloud"]
        assert len(refreshing) == 2 and all(not row.disabled for row in refreshing)
        assert len(buttons) == 8 and all(row.disabled for row in buttons if row not in refreshing)
        assert not any(r.unique_id.endswith("_spools") for r in sensors)
        sensors = [row for row in sensors if row.unique_id.endswith("_printer_status")]
        assert len(sensors) == 2
        states = {hass.states.get(row.entity_id).state: hass.states.get(row.entity_id) for row in sensors}
        compatibility = [hass.states.get(row.entity_id) for row in entities if row.translation_key == "current_status"]
        assert len(compatibility) == 2 and "unknown" in {s.state for s in compatibility}
        assert states["online"].attributes["ace_humidity"] == 34
        assert "ace_humidity" not in states["offline"].attributes
        assert states["online"].attributes["mqtt_ready"] is False
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert identify.await_count == 2
        assert hass.data[DOMAIN]["card_registered"]
        assert frontend.async_panel_exists(hass, DOMAIN)
        panel = hass.data[frontend.DATA_PANELS][DOMAIN]
        version = hass.data[DOMAIN]["assets"]
        assert version.startswith("?v=") and len(version.split("&")[0]) == 19 and "&release=" in version
        assert panel.config["_panel_custom"]["module_url"] == "/anyprinthub-static/panel.js" + version
        assert not panel.require_admin
        modules = hass.data[frontend.DATA_EXTRA_MODULE_URL]
        assert list(modules.urls).count("/anyprinthub-static/anyprinthub-card.js" + version) == 1
        active = entry.runtime_data
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert not active.listeners
        assert not hasattr(entry, "runtime_data")
        assert not frontend.async_panel_exists(hass, DOMAIN)
        broker.assert_not_called()
        download.assert_not_called()


async def test_package_progress_retry_and_separate_mqtt_choice(hass, app):
    rows = {"1": {"id": 1, "name": "Test", "device_status": 2, "machine_type": 20030}}
    alert = ssl.SSLError("synthetic transport detail")
    alert.reason = "TLSV1_ALERT_INSUFFICIENT_SECURITY"
    with (
        patch.object(config_flow, "authorize", return_value=({"account": "42", "token": "session"}, rows)),
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows),
        patch.object(config_flow, "ensure_cache", side_effect=[
            ssl.SSLError("CDN failure"), {"source": "official_slicer_package"},
            {"source": "cache"}, {"source": "cache"},
        ]) as fetch,
        patch.object(config_flow, "verify_cached_broker", side_effect=[alert, None]) as handshake,
        patch.object(runtime, "valid_cache", return_value=b"synthetic"),
        patch.object(runtime, "Broker") as broker,
    ):
        flow = hass.config_entries.flow
        fid = (await start(hass))["flow_id"]
        await flow.async_configure(fid, {"access_token": "fixture"})
        form = await flow.async_configure(fid, {"printers": ["1"]})
        assert form["data_schema"]({}) == {
            "download_package": False, "consent": False, "mqtt_mode": "always", "file_names": False, "query_lights": False,
            "allow_preferences": False, "allow_material_profiles": False,
            **{"query_" + key: False for key in config_flow.QUERIES},
        }
        denied = await flow.async_configure(fid, {"allow_material_profiles": True})
        assert denied["errors"] == {"base": "mqtt_consent_required"}
        denied = await flow.async_configure(fid, {"allow_preferences": True})
        assert denied["errors"] == {"base": "mqtt_consent_required"}
        denied = await flow.async_configure(fid, {"query_lights": True})
        assert denied["errors"] == {"base": "mqtt_consent_required"}
        denied = await flow.async_configure(fid, {"mqtt_mode": "print"})
        assert denied["errors"] == {"base": "mqtt_consent_required"}
        fetch.assert_not_called()

        async def submit(manager, flow_id, mqtt):
            progress = await manager.async_configure(flow_id, {"download_package": True, "consent": mqtt})
            assert progress["type"] is FlowResultType.SHOW_PROGRESS
            assert progress["progress_action"] == "mqtt_ca_download"
            await hass.async_block_till_done()
            assert fetch.call_args.kwargs["from_package"] is True
            assert fetch.call_args.kwargs["consent"] is True
            return await manager.async_configure(flow_id)

        error = await submit(flow, fid, True)
        assert error["errors"] == {"base": "package_failed"}
        assert not any(v for k, v in error["data_schema"]({}).items() if k != "mqtt_mode")
        handshake.assert_not_called()
        rejected = await submit(flow, fid, True)
        assert rejected["errors"] == {"base": "tls_rejected"}
        assert not any(v for k, v in rejected["data_schema"]({}).items() if k != "mqtt_mode")
        entry = (await submit(flow, fid, False))["result"]
        await hass.async_block_till_done()
        assert entry.options == {"mqtt_consent": 0}
        handshake.assert_called_once()
        broker.assert_not_called()
        options = hass.config_entries.options
        form = await options.async_init(entry.entry_id)
        assert (await submit(options, form["flow_id"], True))["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert entry.options == {"mqtt_consent": CONSENT_VERSION}
        broker.return_value.start.assert_called_once()
        assert fetch.call_count == 4 and handshake.call_count == 2
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_abort_package_signals_worker(hass, app):
    started = asyncio.Event()
    loop = asyncio.get_running_loop()
    rows = {"1": {"name": "Test"}}

    def wait_for_abort(*args, cancel, progress, **kwargs):
        progress(0.25)
        loop.call_soon_threadsafe(started.set)
        cancel.wait(5)
        raise InterruptedError()

    with (
        patch.object(config_flow, "authorize", return_value=({"account": "42", "token": "session"}, rows)),
        patch.object(config_flow, "ensure_cache", side_effect=wait_for_abort) as fetch,
    ):
        flow = hass.config_entries.flow
        fid = (await start(hass))["flow_id"]
        await flow.async_configure(fid, {"access_token": "fixture"})
        await flow.async_configure(fid, {"printers": ["1"]})
        await flow.async_configure(fid, {"download_package": True})
        await asyncio.wait_for(started.wait(), timeout=3)
        flow.async_abort(fid)
        assert fetch.call_args.kwargs["cancel"].is_set()
        await hass.async_block_till_done()
        assert not hass.config_entries.async_entries(DOMAIN)


async def test_consent_error_and_cached_mqtt(hass, app):
    rows = {"1": {"id": 1, "name": "Test", "device_status": 2, "machine_type": 20030}}
    with patch.object(config_flow, "authorize", return_value=({"account": "42", "token": "session"}, rows)), \
         patch.object(Cloud, "identify", new_callable=AsyncMock), \
         patch.object(Cloud, "printers", return_value=rows), \
         patch.object(config_flow, "ensure_cache", side_effect=[ValueError(), {"source": "cache"}]) as prepare, \
         patch.object(config_flow, "verify_cached_broker") as handshake, \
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
        result = await submit({"consent": True, "query_lights": True})
        entry = result["result"]
        assert entry.options["query_lights"] is True
        await hass.async_block_till_done()
        options = await hass.config_entries.options.async_init(entry.entry_id)
        saved = options["data_schema"]({})
        assert saved["query_lights"] and saved["consent"] and not saved["allow_preferences"]
        hass.config_entries.options.async_abort(options["flow_id"])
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
        handshake.assert_called_once()

async def test_broker_alert_and_certificate_failure_are_distinct(hass, app):
    rows = {"1": {"name": "Fixture", "device_status": 2}}
    alert = ssl.SSLError("synthetic transport detail")
    alert.reason = "SSLV3_ALERT_HANDSHAKE_FAILURE"
    with (
        patch.object(config_flow, "authorize", return_value=({"account": "42", "token": "session"}, rows)) as auth,
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows),
        patch.object(config_flow, "ensure_cache", side_effect=[
            alert, ssl.SSLCertVerificationError(), ssl.SSLError(), TimeoutError(), alert,
        ]),
        patch.object(runtime, "Broker") as broker,
    ):
        flow = (await start(hass))["flow_id"]
        configure = hass.config_entries.flow.async_configure
        await configure(flow, {"access_token": "fixture"})
        await configure(flow, {"printers": ["1"]})
        for expected in ("tls_rejected", "ca_failed", "tls_failed", "mqtt_unreachable"):
            result = await configure(flow, {"consent": True})
            assert result["errors"] == {"base": expected}
            assert result["step_id"] == "mqtt"
        result = await configure(flow, {"consent": False})
        entry = result["result"]
        await hass.async_block_till_done()
        options = await hass.config_entries.options.async_init(entry.entry_id)
        retry = await hass.config_entries.options.async_configure(options["flow_id"], {"consent": True})
        assert retry["errors"] == {"base": "tls_rejected"}
        hass.config_entries.options.async_abort(options["flow_id"])
        assert entry.options["mqtt_consent"] == 0
        assert entry.runtime_data.cloud_status == "connected"
        assert entry.runtime_data.mqtt_status == "disabled"
        auth.assert_awaited_once()
        broker.assert_not_called()
        assert await hass.config_entries.async_unload(entry.entry_id)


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
        patch.object(config_flow, "ensure_cache", return_value={"source": "mqtt_broker"}) as fetch,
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
        patch.object(config_flow, "ensure_cache", return_value={"source": "mqtt_broker"}) as fetch,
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


async def test_cloud_only_setup_and_reload_exchange_once(hass, monkeypatch):
    """Run real application loading, cloud parsing and HA setup. Stub only HTTP and HTTPS context."""
    monkeypatch.setenv("ANYPRINTHUB_APP_ID", "fixture")
    monkeypatch.setenv("ANYPRINTHUB_APP_SECRET", "synthetic-only")
    monkeypatch.delenv("ANYPRINTHUB_CLIENT_ID", raising=False)
    replies = {
        cloud.LOGIN: {"token": "test-session"},
        cloud.PROFILE: {"id": 42, "user_email": "sample@example.invalid"},
        cloud.PRINTERS: [{"id": 12, "device_status": 1, "name": "Fixture"}],
        cloud.INFO: {"id": 12, "curr_hotbed_temp": 33},
    }

    def request(method, url, **kwargs):
        path = url.removeprefix(cloud.ROOT)
        assert kwargs["allow_redirects"] is False
        if path == cloud.LOGIN:
            assert method == "POST" and kwargs["json"]["device_type"] == "pc"
            assert "XX-Token" not in kwargs["headers"]
        else:
            assert method == "GET" and kwargs["headers"]["XX-Token"] == "test-session"

        async def chunks(size):
            yield json.dumps({"code": 1, "data": replies[path]}).encode()

        response = AsyncMock(status=200, headers={})
        response.__aenter__.return_value = response
        response.content.iter_chunked = chunks
        return response

    with (
        patch.object(config_flow, "secure_request", return_value=True),
        patch("aiohttp.ClientSession.request", side_effect=request) as http,
        patch.object(runtime, "Broker") as broker,
    ):
        flow = (await start(hass))["flow_id"]
        for data in ({"access_token": "fixture"}, {"printers": ["12"]}, {"consent": False}):
            result = await hass.config_entries.flow.async_configure(flow, data)
        entry = result["result"]
        await hass.async_block_till_done()
        assert entry.data == {"account": "42", "token": "test-session", "printers": ["12"]}
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.runtime_data.current("12")["curr_hotbed_temp"].value == "33.0"
        assert sum(call.args[0] == "POST" for call in http.call_args_list) == 1
        broker.assert_not_called()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_signin_reports_failed_phase_and_stops_before_next_request(hass, app):
    with (
        patch.object(Cloud, "login", side_effect=[CloudError(), None, None]) as login,
        patch.object(Cloud, "identify", side_effect=[CloudError(), None]) as profile,
        patch.object(Cloud, "printers", side_effect=CloudError()) as printers,
    ):
        flow = (await start(hass))["flow_id"]
        for expected in ("exchange_failed", "profile_failed", "printers_failed"):
            result = await hass.config_entries.flow.async_configure(flow, {"access_token": "fixture"})
            assert result["errors"]["base"] == expected
        assert (login.await_count, profile.await_count, printers.await_count) == (3, 2, 1)
        assert not hass.config_entries.async_entries(DOMAIN)
        hass.config_entries.flow.async_abort(flow)


async def test_login_limits_are_isolated_and_survive_new_flow(hass, app):
    with patch.object(config_flow, "authorize", side_effect=[
        CloudError("rate_limited", retry_at=time.monotonic() + 120),
        ({"account": "42", "token": "session"}, {"1": {"name": "First"}}),
    ]) as authorize:
        for _ in range(2):
            flow = (await start(hass))["flow_id"]
            result = await hass.config_entries.flow.async_configure(flow, {"access_token": "temporary"})
            assert result["errors"]["base"] == "rate_limited"
            hass.config_entries.flow.async_abort(flow)
        flow = (await start(hass))["flow_id"]
        result = await hass.config_entries.flow.async_configure(flow, {"access_token": "unrelated"})
        assert result["step_id"] == "printers"
        assert authorize.await_count == 2
        assert "temporary" not in repr(hass.data[DOMAIN]["cooldowns"])
        hass.config_entries.flow.async_abort(flow)


def fixture_entry(hass, account="42"):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=account,
        data={"account": account, "token": "private-token", "printers": ["991111", "992222"]},
    )
    entry.add_to_hass(hass)
    return entry


async def test_spool_sensors_follow_box_slot_and_printer(hass, app):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    rack = {"id": -1, "slots": [{"index": 3, "status": 5, "type": "TPU"}]}
    primary = {"id": 0, "loaded_slot": 0, "slots": [{"index": 0, "status": 5, "type": "PLA"}]}
    secondary = {"id": 1, "loaded_slot": -1, "slots": [{"index": 1, "status": 5, "type": "PLA"}]}
    boxes = [secondary, rack, primary]
    rows = {pid: {"machine_type": 20030, "device_status": 1, "multi_color_box": boxes},
            other: {"machine_type": 20021, "device_status": 2}}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows),
        # The real X can report all sources in the list and just the rack in /info.
        patch.object(Cloud, "info", return_value={"multi_color_box": rack}),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "control", new_callable=AsyncMock) as send,
        patch.object(runtime, "time") as clock,
    ):
        clock.monotonic.return_value = 100
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        active._mqtt_event("ready")
        registry = er.async_get(hass)
        entities = {e.unique_id: e for e in er.async_entries_for_config_entry(registry, entry.entry_id)
                    if e.domain == "sensor"}

        def entity(key, printer=pid):
            return entities[f"{entry.entry_id}_{printer}_{key}"]

        def state(key, printer=pid):
            return hass.states.get(entity(key, printer).entity_id)

        assert len([uid for uid in entities if uid.endswith("_spools")]) == 3
        for key in ("material_rack_spools", "ace_spools", "secondary_ace_spools"):
            assert entity(key).device_id == entity("printer_status").device_id
            assert state(key).state == "active"
            assert f"{entry.entry_id}_{other}_{key}" not in entities
            assert state(key).attributes["spool_info"] == state("printer_status").attributes["filament"][key]["spool_info"]
        assert state("material_rack_spools").attributes["spool_info"][3]["reserved_by_ace"]

        def emit(action, status, data):
            event = report({"type": "multiColorBox", "action": action, "state": status, "data": data}, "20030")
            active._mqtt_event("report", pid, event, "multiColorBox")

        emit("refresh", "success", {"multi_color_box": [{"id": 1, "slots": [
            {"index": 1, "type": "PETG", "status": 5, "sku": "private-value"}]}]})
        emit("autoUpdateInfo", "done", {"id": 1, "loaded_slot": 1})
        clock.monotonic.return_value = 160
        await active._tick(None)
        slot = state("secondary_ace_spools").attributes["spool_info"][1]
        assert (slot["display_slot"], slot["material_type"], slot["fed"]) == (9, "PETG", True)
        assert "private-value" not in str(state("printer_status").attributes)
        assert state("ace_spools").attributes["loaded_slot"] == 0
        emit("autoUpdateInfo", "done", {"id": 1, "loaded_slot": -1})
        assert not state("secondary_ace_spools").attributes["spool_info"][1]["fed"]
        clock.monotonic.return_value = 220
        await active._tick(None)
        assert state("secondary_ace_spools").attributes["spool_info"][1]["material_type"] == "PLA"
        emit("getInfo", "success", {"multi_color_box": [secondary]})
        boxes[:] = [rack]
        clock.monotonic.return_value = 280
        await active._tick(None)
        assert state("secondary_ace_spools").state == state("ace_spools").state == "unavailable"
        assert state("material_rack_spools").attributes["spool_info"][3]["ams_index"] == 3
        active._mqtt_event("report", pid, {"printer_online": Reading("off")}, "onlineReport")
        assert state("material_rack_spools").state == "unavailable"
        assert "filament" not in state("printer_status").attributes
        send.assert_not_awaited()
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert not active.listeners


async def test_ace_partial_report_and_cloud_refresh(hass, app):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    rows = {pid: {"machine_type": 20030, "device_status": 1},
            other: {"machine_type": 20021, "device_status": 2}}
    boxes = [{"id": -1, "temp": 99}, {"id": 1, "model_id": 40002, "temp": 21, "humidity": 34},
             {"id": 0, "model_id": 40002, "temp": 23, "humidity": 40}]
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows),
        patch.object(Cloud, "info", return_value={"multi_color_box": boxes}),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "control", new_callable=AsyncMock) as send,
        patch.object(runtime, "time") as clock,
    ):
        clock.monotonic.return_value = 100
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        active._mqtt_event("ready")
        sensor = next(s.entity_id for s in hass.states.async_all("sensor")
                      if s.attributes.get("anyprinthub") and s.state == "online")

        def measurements():
            attrs = hass.states.get(sensor).attributes
            return tuple(attrs.get(k) for k in ("ace_temperature", "ace_humidity",
                                                "secondary_ace_temperature", "secondary_ace_humidity"))

        assert measurements() == (23, 40, 21, 34)
        update = report({"type": "multiColorBox", "action": "getInfo", "state": "success",
                         "data": {"multi_color_box": [{"id": 1, "model_id": 40002,
                                                       "temp": 29, "humidity": 0}]}}, "20030")
        active._mqtt_event("report", pid, update, "multiColorBox")
        assert measurements() == (23, 40, 29, 0)
        boxes[2]["temp"] = 24
        clock.monotonic.return_value = 160
        await active._tick(None)
        assert measurements() == (24, 40, 29, 0)
        # A later report for box 0 must not refresh the timestamps for box 1.
        first = report({"type": "multiColorBox", "action": "getInfo", "state": "success",
                        "data": {"multi_color_box": {"id": 0, "temp": 27}}}, "20030")
        active._mqtt_event("report", pid, first, "multiColorBox")
        assert measurements() == (27, 40, 29, 0)
        clock.monotonic.return_value = 220
        await active._tick(None)
        assert measurements() == (27, 40, 21, 34)
        active._mqtt_event("report", pid, update, "multiColorBox")
        active._mqtt_event("report", pid, {"printer_online": Reading("off")}, "onlineReport")
        assert measurements() == (None, None, None, None)
        clock.monotonic.return_value = 280
        await active._tick(None)
        assert measurements() == (24, 40, 21, 34)
        send.assert_not_awaited()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_kobra_x_drying_tracks_each_box_without_commands(hass, app):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    rows = {pid: {"machine_type": 20030, "device_status": 1},
            other: {"machine_type": 20029, "device_status": 2}}
    boxes = [{"id": -1}, {"id": 0, "drying_status": {"status": 0}},
             {"id": 1, "drying_status": {"status": 1, "remain_time": 45, "target_temp": 40}}]
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows) as printers,
        patch.object(Cloud, "info", return_value={"multi_color_box": boxes}) as info,
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "control", new_callable=AsyncMock) as send,
        patch.object(runtime, "async_call_later") as timer,
        patch.object(runtime, "time") as clock,
    ):
        clock.monotonic.return_value = 100
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        active._mqtt_event("ready")
        sensor = next(s.entity_id for s in hass.states.async_all("sensor")
                      if s.attributes.get("anyprinthub") and s.state == "online")

        def attrs():
            return hass.states.get(sensor).attributes

        def emit(box, status, action="autoUpdateDryStatus"):
            message = {"type": "multiColorBox", "action": action, "state": "success",
                       "data": {"multi_color_box": [{"id": box, "drying_status": status}]}}
            active._mqtt_event("report", pid, report(message, "20030"), "multiColorBox")

        assert attrs()["dry_status_is_drying"] is False
        assert attrs()["secondary_dry_status_remaining_time"] == 45
        emit(0, {"status": 1, "duration": 480, "remain_time": 4, "target_temp": 50}, "setDry")
        assert attrs()["dry_status_total_duration"] == 480
        emit(0, {"status": 1, "duration": 28800, "remain_time": 3, "target_temp": 50})
        assert attrs()["dry_status_total_duration"] == 480
        assert "secondary_dry_status_total_duration" not in attrs()
        assert attrs()["dry_status_is_drying"] is True
        assert attrs()["dry_status_target_temperature"] == 50
        assert attrs()["dry_status_remaining_time"] == 3
        assert timer.call_args.args[1:] == (60, active._drying_tick)
        clock.monotonic.return_value = 160
        timer.call_args.args[2](None)
        assert attrs()["dry_status_remaining_time"] == 2
        assert printers.await_count == info.await_count == 1
        await active._tick(None)
        assert attrs()["dry_status_remaining_time"] == 2
        emit(0, None, "getInfo")
        assert attrs()["dry_status_remaining_time"] == 2
        emit(1, {"status": 1, "target_temp": 46, "remain_time": 8}, "getInfo")
        assert attrs()["secondary_dry_status_target_temperature"] == 46
        clock.monotonic.return_value = 220
        await active._tick(None)
        assert attrs()["dry_status_remaining_time"] == 1
        assert attrs()["secondary_dry_status_remaining_time"] == 7
        emit(1, {"status": 0}, "setDry")
        assert attrs()["secondary_dry_status_is_drying"] is False
        assert attrs()["secondary_dry_status_target_temperature"] == 0
        clock.monotonic.return_value = 280
        active._drying_tick(None)
        assert attrs()["dry_status_is_drying"] is False
        assert attrs()["dry_status_remaining_time"] == 0
        assert active._cancel_drying is None
        await active._tick(None)
        assert attrs()["secondary_dry_status_is_drying"] is False
        emit(0, {"status": 1, "remain_time": 10})
        active._mqtt_event("report", pid, {"printer_online": Reading("off")}, "onlineReport")
        assert not any("dry_status" in key for key in attrs())
        assert active._cancel_drying is None
        active._mqtt_event("report", pid, {"printer_online": Reading("on")}, "onlineReport")
        emit(0, {"status": 1, "remain_time": 10})
        assert active._cancel_drying is not None
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert active._cancel_drying is None
        send.assert_not_awaited()


async def test_dynamic_polling_and_job_transitions(hass, app):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    rows = {key: {"device_status": 1, "machine_type": 20024} for key in (pid, other)}
    job = {"id": 7, "print_status": 6, "pause": 0, "progress": 0}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows) as printers,
        patch.object(Cloud, "projects", side_effect=lambda _, **kwargs: {pid: job.copy()}) as projects,
        patch.object(Cloud, "info", return_value={"curr_nozzle_temp": 20}) as info,
        patch.object(Cloud, "control", new_callable=AsyncMock) as send,
        patch.object(runtime, "async_call_later") as timer,
        patch.object(runtime, "time") as clock,
    ):
        clock.monotonic.return_value = 100
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        active._mqtt_event("ready")

        def emit(state):
            active._mqtt_event("report", pid, report({"type": "print", "state": state}, "20024"))

        async def fire(at):
            assert active._next_poll() == at
            clock.monotonic.return_value = at
            await timer.call_args.args[2](None)

        assert timer.call_args.args[1] == 60
        projects.assert_not_awaited()
        active._mqtt_event("report", pid, {"work_state": Reading("free")})
        assert active._next_poll() == 160
        clock.monotonic.return_value = 110
        active._mqtt_event("report", pid, {"work_state": Reading("busy")})
        assert timer.call_args.args[1] == 5 and "job_state" not in active.current(pid)
        clock.monotonic.return_value = 112
        active._mqtt_event("report", pid, {"work_state": Reading("busy")})
        active._mqtt_event("report", other, {"curr_nozzle_temp": Reading("25", "°C")})
        emit("hotbed_heating")
        emit("auto_leveling")
        await active._tick(None)
        assert printers.await_count == 1
        rows[pid]["is_printing"] = 2
        await fire(115)
        assert active.current(pid)["job_phase"].value == "auto_leveling"
        assert active.current(other)["curr_nozzle_temp"].value == "25"
        assert timer.call_args.args[1] == 30
        assert (await async_get_config_entry_diagnostics(hass, entry))["cloud_poll_interval"] == 30
        assert any(s.attributes.get("job_phase") == "auto_leveling" for s in hass.states.async_all("sensor"))
        job["print_status"] = 1
        await fire(145)
        assert [c.args[0] for c in info.await_args_list] == [pid, other, pid, pid]
        assert active.current(pid)["job_phase"].value == "printing"
        emit("paused")
        job["pause"] = 1
        await fire(205)
        assert active._poll_interval() == 60
        emit("resumed")
        job["pause"] = 0
        assert active._next_poll() == 235
        clock.monotonic.return_value = 209
        emit("canceled")
        await fire(214)  # Cloud still lists the old print.
        assert active.current(pid)["job_state"].value == "cancelled"
        assert active._poll_interval() == 60
        job["id"] = 8
        await fire(274)
        assert active.current(pid)["job_phase"].value == "printing"
        await fire(279)
        rows[pid]["device_status"] = 2
        await fire(309)
        assert active.current(pid) == {"printer_online": Reading("off")}
        await fire(314)
        assert active._next_poll() == 374
        send.assert_not_awaited()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_report_during_other_printer_request_and_cooldown(hass, app):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    rows = {key: {"device_status": 1, "machine_type": 20024} for key in (pid, other)}
    rows[pid]["is_printing"] = 2
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows) as printers,
        patch.object(Cloud, "projects", return_value={pid: {"id": 1, "print_status": 1}}),
        patch.object(Cloud, "info", return_value={}) as info,
        patch.object(Cloud, "control", new_callable=AsyncMock) as send,
        patch.object(runtime, "async_call_later"),
        patch.object(runtime, "time") as clock,
        patch("custom_components.anyprinthub.time", clock),
    ):
        clock.monotonic.return_value = 100
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        active._mqtt_event("ready")

        async def detail(key):
            if key == other:
                clock.monotonic.return_value = 161
                active._mqtt_event("report", pid, report({"type": "print", "state": "finished",
                                                        "data": {"progress": 100}}, "20024"))
            return {}

        info.side_effect = detail
        clock.monotonic.return_value = 160
        await active._tick(None)
        assert active.current(pid)["job_phase"].value == "finished"
        assert active._next_poll() == 166
        rows[pid]["is_printing"] = 1
        clock.monotonic.return_value = 166
        await active._tick(None)
        assert active.current(pid)["job_progress"].value == "100.0"
        assert active._next_poll() == 226
        printers.side_effect = CloudError("rate_limited", 429, retry_at=300)
        clock.monotonic.return_value = 226
        await active._tick(None)
        active._mqtt_event("report", pid, {"work_state": Reading("busy")})
        assert active._next_poll() == 300
        clock.monotonic.return_value = 240
        await active._tick(None)
        assert printers.await_count == 4
        send.assert_not_awaited()
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("stop_first", [True, False])
async def test_stop_and_unload_release_runtime_once(hass, app, caplog, stop_first):
    entry = fixture_entry(hass)
    hass.config_entries.async_update_entry(entry, options={"mqtt_consent": CONSENT_VERSION})
    row = {"device_status": 2, "machine_type": 20030, "key": "fixture"}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={"991111": row}),
        patch.object(runtime, "valid_cache", return_value=b"synthetic"),
        patch.object(runtime, "Broker") as broker,
        patch.object(runtime, "async_call_later") as timer,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        worker = broker.return_value
        worker.start.assert_called_once()
        if not stop_first:
            assert await hass.config_entries.async_unload(entry.entry_id)
            assert active._closed
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        assert active._closed and active.session.closed
        if stop_first:
            assert await hass.config_entries.async_unload(entry.entry_id)
        timer.return_value.assert_called_once_with()
        worker.stop.assert_called_once_with()
        worker.join.assert_called_once_with()
        assert "Unable to remove unknown job listener" not in caplog.text


async def test_cloud_limit_survives_reload_and_does_not_block_second_account(hass, app):
    one = fixture_entry(hass)
    deadline = time.monotonic() + 120
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock) as identify,
        patch.object(Cloud, "printers", side_effect=[
            {}, CloudError("rate_limited", 429, retry_at=deadline), {},
        ]) as printers,
        patch.object(Cloud, "login", new_callable=AsyncMock) as login,
    ):
        assert await hass.config_entries.async_setup(one.entry_id)
        active = one.runtime_data
        active._last_poll = None
        await active._tick(None)
        assert active.cloud_status == "rate_limited"
        active._mqtt_event("ready")
        active._mqtt_event("disconnected", None, time.monotonic() + 30)
        assert active._next_poll() == deadline
        await active._tick(None)
        assert printers.await_count == 2
        assert active.cloud_status == "rate_limited"
        assert one.data["token"] == "private-token"
        await hass.config_entries.async_reload(one.entry_id)
        await hass.async_block_till_done()
        assert one.state is config_entries.ConfigEntryState.SETUP_RETRY
        assert identify.await_count == 1
        assert (await async_get_config_entry_diagnostics(hass, one))["cloud_status"] == "rate_limited"
        two = fixture_entry(hass, "43")
        assert await hass.config_entries.async_setup(two.entry_id)
        assert two.runtime_data.cloud_status == "connected"
        assert identify.await_count == 2 and printers.await_count == 3
        login.assert_not_awaited()
        assert await hass.config_entries.async_unload(one.entry_id)
        assert await hass.config_entries.async_unload(two.entry_id)


async def test_connection_diagnostics_per_printer_and_no_raw_data(hass, app):
    entry = fixture_entry(hass)
    rows = {
        "991111": {"name": "private-name", "key": "private-key", "device_status": 1},
        "992222": {"name": "other", "device_status": 2},
    }
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows),
        patch.object(Cloud, "info", side_effect=CloudError("cannot_connect", 503)),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        assert active.cloud_status == "partial"
        active._mqtt_event("subscribing")
        update = {"job_progress": Reading("45", "%")}
        active._mqtt_event("report", "991111", update)
        assert active.printer_traffic("991111")["mqtt_received"] == 0
        active._mqtt_event("ready")
        active._mqtt_event("report", "991111", update)
        active._mqtt_event("disconnected", None, time.monotonic() + 60)
        active._mqtt_event("report", "992222", update)
        assert active.printer_traffic("992222")["mqtt_received"] == 0
        attributes = [s.attributes for s in hass.states.async_all("sensor") if s.attributes.get("anyprinthub")]
        assert sum("last_mqtt_report" in a for a in attributes) == 1
        assert all(a["mqtt_retry_at"] and not a["mqtt_ready"] for a in attributes)
        active.last_server_code = 123456789
        active.last_problem["unexpected"] = "private-details"
        result = await async_get_config_entry_diagnostics(hass, entry)
        assert result["last_error"] == "disconnected" and result["last_cloud_success"]
        assert result["printers"][0]["last_mqtt_report"]
        assert result["printers"][1]["last_mqtt_report"] is None
        assert not any(word in json.dumps(result) for word in [
            "private", "991111", "992222", "123456789", entry.entry_id, "unexpected", "dummy",
        ])
        active._mqtt_event("connecting")
        assert "mqtt_retry_at" not in active.connection_details("991111")
        active._mqtt_event("tls_rejected", None, time.monotonic() + 60)
        result = await async_get_config_entry_diagnostics(hass, entry)
        assert result["last_error"] == result["mqtt_status"] == "tls_rejected"
        assert result["mqtt_retry_at"] and result["cloud_status"] == "partial"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_passive_per_printer_diagnostics_and_work_state(hass, app):
    entry = fixture_entry(hass)
    hass.config_entries.async_update_entry(entry, options={"mqtt_consent": CONSENT_VERSION})
    pid, other = "991111", "992222"
    rows = {
        pid: {"machine_type": 20030, "key": "private-key", "device_status": 1},
        other: {"machine_type": 20024, "device_status": 2},
    }
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "control", new_callable=AsyncMock) as send,
        patch.object(runtime, "valid_cache", return_value=b"synthetic"),
        patch.object(runtime.Broker, "start"),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        active._mqtt_event("ready")
        active._mqtt_event("message", pid, None, "private-value")
        assert not active._updates and not active.printer_traffic(pid)["last_mqtt_report"]
        active._mqtt_event("report", pid, {"work_state": Reading("free")}, "status/workReport")
        active._mqtt_event("message", pid, None, "ack")
        active._mqtt_event("message", "not-selected", None, "info")
        sensors = [s for s in hass.states.async_all("sensor") if s.attributes.get("anyprinthub")]
        online = next(s.attributes for s in sensors if s.state == "online")
        assert online["work_state"] == "free" and "job_state" not in online
        assert online["mqtt_subscribed"] and online["mqtt_received"] == 3 and online["mqtt_processed"] == 1
        assert online["last_mqtt_message_type"] == "ack" and online["last_mqtt_report_type"] == "status/workReport"
        result = await async_get_config_entry_diagnostics(hass, entry)
        first, second = result["printers"]
        assert first["last_mqtt_message"] and first["last_mqtt_report"]
        assert first["mqtt_types"] == {
            "other": {"received": 1, "processed": 0}, "ack": {"received": 1, "processed": 0},
            "status/workReport": {"received": 1, "processed": 1},
        }
        assert not second["mqtt_subscribed"] and second["mqtt_received"] == 0
        assert not any(key in json.dumps(result) for key in ("private", pid, other, "not-selected"))
        active._mqtt_event("report", pid, {"work_state": Reading("busy")}, "status/workReport")
        assert not active.can_control(pid, "pause_print")
        active._mqtt_event("report", pid, {"printer_online": Reading("off")}, "onlineReport")
        assert not any("work_state" in s.attributes for s in hass.states.async_all("sensor"))
        rows[pid]["key"] = "replacement"
        await active._sync_account()
        assert active.printer_traffic(pid)["mqtt_received"] == 0
        send.assert_not_awaited()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_expired_session_requests_reauth_only_once(hass, app):
    entry = fixture_entry(hass)
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", side_effect=[{}, CloudError("invalid_auth", 401)]) as printers,
        patch.object(type(entry), "async_start_reauth") as reauth,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        active._last_poll = None
        await active._tick(None)
        await active._tick(None)
        reauth.assert_called_once()
        assert printers.await_count == 2
        assert active.cloud_status == "invalid_auth"
        assert "next_cloud_poll" not in active.connection_details("991111")
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_remember_access_reconfigures_without_new_login(hass, app):
    rows = {"1": {"name": "First"}, "2": {"name": "Second"}}

    async def identify(client, expected=None):
        client.account = "42"

    async def login(client, access):
        client.token = "session"

    with (
        patch.object(Cloud, "identify", identify),
        patch.object(Cloud, "login", autospec=True, side_effect=login) as exchange,
        patch.object(Cloud, "printers", return_value=rows),
    ):
        flow = hass.config_entries.flow
        fid = (await start(hass))["flow_id"]
        await flow.async_configure(fid, {"access_token": "fixture", "remember_access": True})
        await flow.async_configure(fid, {"printers": ["1"]})
        entry = (await flow.async_configure(fid, {"consent": False}))["result"]
        await hass.async_block_till_done()
        assert entry.data["renewal_access"] == "fixture"
        result = await flow.async_init(DOMAIN, context={
            "source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id,
        })
        assert result["step_id"] == "printers"
        result = await flow.async_configure(result["flow_id"], {"printers": ["2"]})
        assert result["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()
        assert entry.data["printers"] == ["2"]
        assert exchange.await_count == 1
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("wrong_account", [False, True])
async def test_single_session_exchange_replaces_mqtt_only_for_same_account(hass, app, wrong_account):
    entry = fixture_entry(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "renewal_access": "synthetic-access"},
                                           options={"mqtt_consent": CONSENT_VERSION})
    rows = {"991111": {"machine_type": 20030, "key": "fixture", "device_status": 2}}

    async def exchange(client, access):
        assert access == "synthetic-access"
        client.token = "renewed"

    async def identify(client, expected):
        assert expected == "42"
        if client.token == "renewed" and wrong_account:
            raise CloudError("wrong_account")
        client.account = expected
        client.email = "synthetic"

    with (
        patch.object(Cloud, "identify", identify),
        patch.object(Cloud, "login", autospec=True, side_effect=exchange) as login,
        patch.object(Cloud, "printers", side_effect=[rows, CloudError("invalid_auth"), rows]),
        patch.object(runtime, "valid_cache", return_value=b"synthetic"),
        patch.object(runtime, "Broker") as broker,
        patch.object(type(entry), "async_start_reauth") as reauth,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        stale = broker.call_args.args[-1]
        active._last_poll = None
        await asyncio.gather(active._tick(None), active._tick(None))
        assert login.await_count == 1
        broker.return_value.stop.assert_called_once()
        stale("ready")
        await hass.async_block_till_done()
        assert active.mqtt_status != "ready"
        if wrong_account:
            assert entry.data["token"] == "private-token" and broker.call_count == 1
            reauth.assert_called_once()
        else:
            assert entry.data["token"] == "renewed" and broker.call_count == 2
            assert broker.call_args.args[2] == "renewed"
            reauth.assert_not_called()
        assert "synthetic-access" not in json.dumps(await async_get_config_entry_diagnostics(hass, entry))
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("enabled", [False, True])
async def test_slicer_light_queries_and_mqtt_lifetime(hass, app, enabled):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    options = {"mqtt_consent": CONSENT_VERSION}
    if enabled:
        options["query_lights"] = True
    hass.config_entries.async_update_entry(entry, options=options)
    row = {"device_status": 1, "machine_type": 20030, "key": "fixture", "is_printing": 1}
    twin = dict(row, machine_type=29999, model="Kobra 3", key="twin", type_function_ids=[40])
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: twin}),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "projects", return_value={}),
        patch.object(Cloud, "query_lights", new_callable=AsyncMock) as query,
        patch.object(Cloud, "adjust", new_callable=AsyncMock) as switch,
        patch.object(runtime, "valid_cache", return_value=b"synthetic"),
        patch.object(runtime, "Broker") as broker,
    ):
        broker.return_value.routes = {("20030", "fixture"): pid, ("29999", "twin"): other}
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        active._mqtt_event("subscribing")
        await hass.async_block_till_done()
        query.assert_not_awaited()
        active._mqtt_event("ready")
        active._mqtt_event("ready")
        await hass.async_block_till_done()
        assert [c.args[0] for c in query.await_args_list] == ([pid, other] if enabled else [])

        def lights(target):
            return active.hardware_view(target)["items"]

        def reply(target, rows):
            packet = {"type": "light", "action": "query", "state": "done", "data": {"lights": rows}}
            active._mqtt_event("report", target, report(packet, active.profile(target).model.codec), "light")

        assert lights(other)["camera_light"] == {"type": 3, "current": None}
        reply(other, [{"type": 1, "status": 1}, {"type": "3", "status": "0"}])
        assert lights(other)["camera_light"]["current"] is False
        assert lights(other)["printhead_light"]["current"] is True
        assert lights(pid)["camera_light"]["current"] is None
        reply(pid, [{"type": 3, "status": 1}])
        stamp, reading = active._recent[pid]["light_3"]
        active._recent[pid]["light_3"] = stamp - 181, reading
        await active._sync_account()
        old = lights(pid)["camera_light"]
        assert old["current"] is None and old["last"] is True and old["reported_at"]
        reply(other, [{"type": 2, "status": 0}])
        assert set(lights(other)) == {"box_light"}
        reply(other, [])
        assert not active.hardware_view(other)
        active._mqtt_event("disconnected")
        assert lights(pid)["camera_light"]["current"] is None
        assert "last" not in lights(pid)["camera_light"]
        active._mqtt_event("ready")
        await hass.async_block_till_done()
        assert query.await_count == (2 if enabled else 0)
        # Reappearing devices get one read after the reconnect delay. The other
        # printer stays offline and unsolicited late light data cannot revive it.
        active._mqtt_event("report", pid, {"printer_online": Reading("off")}, "onlineReport")
        active._mqtt_event("report", other, {"printer_online": Reading("off")}, "onlineReport")
        active._light_retry_after.clear()
        reply(pid, [{"type": 3, "status": 1}])
        assert not active.hardware_view(pid)
        active._mqtt_event("report", pid, {"printer_online": Reading("on")}, "onlineReport")
        await hass.async_block_till_done()
        assert lights(pid)["camera_light"]["current"] is None
        assert query.await_count == (3 if enabled else 0)
        if enabled:
            query.assert_awaited_with(pid)
        switch.assert_not_awaited()
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("enabled", [False, True])
async def test_preferences_gate_state_and_readback(hass, app, hass_ws_client, enabled):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    hass.config_entries.async_update_entry(entry, options={"mqtt_consent": CONSENT_VERSION,
                                                           "allow_preferences": enabled})
    row = {"device_status": 1, "machine_type": 20030, "key": "fixture", "is_printing": 1}
    flags = {"jam": True, "refill": True}
    home = {"heads": 1, "features": ["fod_support"], "queue": True, "flush": 0}
    ai = {"status": 3, "sensitivity_level": [0, 1, 0], "notice_type": [0, 1, 0]}
    writes = []

    async def command(target, order, data=None):
        assert target == pid
        if order == 1242:
            rt._mqtt_event("ai", other, {})
            rt._mqtt_event("ai", pid, ai.copy())
            rt.preferences.next_query.clear()
            return
        writes.append((order, data))
        if order == 1253:
            flags["jam"] = False
        elif order == 1243:
            ai.update(data["ai_settings"])

    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row}),
        patch.object(Cloud, "info", return_value={"version": {"firmware_version": "1.0"}}),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "projects", return_value={}),
        patch.object(Cloud, "overview", return_value=home),
        patch.object(Cloud, "assistant_flags", side_effect=lambda *a: flags.copy()),
        patch.object(Cloud, "preference", side_effect=command) as request,
        patch.object(Cloud, "queue", return_value={"list": [{"name": "item", "url": "ignored"}]}),
        patch.object(runtime, "valid_cache", return_value=b"synthetic"),
        patch.object(runtime, "Broker") as broker,
    ):
        broker.return_value.routes = {("20030", "fixture"): pid}
        assert await hass.config_entries.async_setup(entry.entry_id)
        rt = entry.runtime_data
        rt._mqtt_event("ready")
        await hass.async_block_till_done()
        request.assert_not_awaited()
        entity = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        summary = hass.states.get(entity).attributes["workbench"]
        assert "refill" not in summary["assist"] and summary["ai_available"] and summary["flush"] == 0
        client = await hass_ws_client(hass)
        seq = 0

        async def ws(group, success=True, **extra):
            nonlocal seq
            seq += 1
            rt.preferences.next_query.clear()
            await client.send_json({"id": seq, "type": "anyprinthub/preferences", "group": group,
                                    "entity_id": entity, "action": "apply" if extra else "read", **extra})
            result = await client.receive_json()
            assert result["success"] is success, result
            return result.get("result")

        assert await ws("queue") == {"items": [{"name": "item"}], "more": False}
        view = await ws("assist")
        assert view["values"] == {"jam": True}
        assert ("revision" in view) == enabled
        change = {"revision": view.get("revision", "0" * 32), "field": "jam", "value": False, "confirmed": True}
        await ws("assist", False, **dict(change, confirmed=False))
        if enabled:
            flags["jam"] = False
            await ws("assist", False, **change)
            flags["jam"] = True
            change["revision"] = (await ws("assist"))["revision"]
            assert (await ws("assist", **change))["verified"]
            assert writes.pop() == (1253, {"assistant_settings": [{"option": 4, "value": 0}]})
            await ws("assist", False, **change)
            view = await ws("flush")
            result = await ws("flush", revision=view["revision"], field="flush", value=20, confirmed=True)
            assert result == {"verified": False}
            assert writes.pop() == (1254, {"flush_volume": 20})
        else:
            assert view["reason"] == "locked"
            await ws("assist", False, **change)
        view = await ws("ai")
        assert view["values"]["pause"] is True
        if enabled:
            result = await ws("ai", revision=view["revision"], field="pause", value=False, confirmed=True)
            assert result["verified"] and writes.pop()[0] == 1243
        ai["status"] |= 4
        future = await ws("ai")
        assert future["reason"] == "extended" and "revision" not in future
        assert future["values"]["spaghetti"] and "shell" not in str(future)
        assert not writes
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("unit", ["printer", "ace0", "ace1"])
@pytest.mark.parametrize("native", [False, True])
async def test_maintenance_review_and_once_only(hass, app, hass_ws_client, hass_admin_user, unit, native):
    from homeassistant.core import Context
    from custom_components.anyprinthub.maintenance import Firmware
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    row = dict(device_status=1, key="fixture", machine_type=20030, is_printing=1)
    version = dict(firmware_version="1.0", target_version="1.1", need_update=1)
    info = dict(version=version, multi_color_box_version=[dict(version, box_id=i) for i in (0, 1)],
                multi_color_box=[dict(id=i, model="ACE Pro", drying_status={"status": 0}) for i in (0, 1)])
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: dict(row, device_status=2, key="other")}),
        patch.object(Cloud, "info", return_value=info),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "projects", return_value={}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "install_firmware", new_callable=AsyncMock) as send,
        patch.object(runtime, "Broker") as broker,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        rt = entry.runtime_data
        rt.broker = broker.return_value
        rt.broker.routes = {("20030", "fixture"): pid}
        rt._mqtt_event("ready")
        status = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        client = await hass_ws_client(hass)
        seq = 0

        async def ws(action, success=True, **extra):
            nonlocal seq
            seq += 1
            await client.send_json({"id": seq, "type": "anyprinthub/assistant", "action": action,
                                    "entity_id": status, **extra})
            result = await client.receive_json()
            assert result["success"] is success, result
            return result.get("result")

        assert (await ws("check_install"))["subscribed"]
        await ws("record")
        rt._api_sample(pid, "detail", "ok", 13)
        rt._mqtt_event("message", pid, kind="private-topic")
        recording = (await ws("stop_record"))["recording"]
        assert not recording["active"] and "private-topic" not in str(recording)
        assert [x["kind"] for x in recording["samples"]] == ["detail", "other"]
        first = await ws("firmware_review", unit=unit)
        confirm = dict(confirmed=True, unit=unit, revision=first["revision"])
        await ws("firmware_install", False, unit=unit, revision=first["revision"])
        row["is_printing"] = 2
        await ws("firmware_install", False, **confirm)
        row["is_printing"] = 1
        await ws("firmware_install", False, **confirm)
        confirm["revision"] = (await ws("firmware_review", unit=unit))["revision"]
        info["multi_color_box"][1]["drying_status"]["status"] = 1
        await ws("firmware_install", False, **confirm)
        info["multi_color_box"][1]["drying_status"]["status"] = 0
        confirm["revision"] = (await ws("firmware_review", unit=unit))["revision"]
        send.assert_not_awaited()
        assert (await ws("health"))["1"]["drops"] == 0
        if native:
            response = await ws("firmware_arm", **confirm)
            async def install(uid):
                await hass.services.async_call("update", "install", response, blocking=True,
                                               context=Context(user_id=uid))
            with pytest.raises(HomeAssistantError):
                await install(None)
            send.assert_not_awaited()
            await install(hass_admin_user.id)
            with pytest.raises(HomeAssistantError):
                await install(hass_admin_user.id)
        else:
            assert (await ws("firmware_install", **confirm))["accepted"]
        restored = Firmware(rt)
        await restored.restore()
        assert restored.locked(pid) and pid in restored.restored
        rt._homes[pid]["firmware"][unit]["current"] = "1.1"
        assert not restored.locked(pid) and restored.outcome[pid] == "verified"
        rt._homes[pid]["firmware"][unit]["current"] = "1.0"
        await ws("firmware_install", False, **confirm)
        send.assert_awaited_once_with(pid, unit, "1.0", "1.1")
        assert rt.firmware.locked(pid) and not rt.files.ready(pid)
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_assistant_entities_export_and_single_use_part_selection(hass, app, hass_ws_client):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    row = {"device_status": 1, "machine_type": 20030, "key": "fixture",
           "is_printing": 2, "type_function_ids": [22, 48]}
    home = {"part_skip": True, "heads": 1, "reason": 10003}
    info = {"version": {"firmware_version": "1.0", "target_version": "1.1", "need_update": 1},
            "multi_color_box_version": [{"box_id": i, "firmware_version": "2.0", "need_update": 0}
                                        for i in [0, 1]]}
    job = {"printer_id": pid, "id": 8, "taskid": 9, "print_status": 1, "pause": 0, "progress": 10,
           "gcode_name": "hidden.gcode", "fan_speed_pct": 35}
    file = {"file_support_skip": 1, "firmware_support_skip": 1, "objects_skip_parts": ["a", "b", "c"]}
    prior = ["b"]

    async def reply(target, task):
        rt._mqtt_event("skip", target, {"taskid": task, "objects_skip_parts": prior.copy()})

    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: dict(row, device_status=2, key="other")}),
        patch.object(Cloud, "info", return_value=info),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "projects", side_effect=lambda *a, **k: {pid: job.copy()}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "overview", return_value=home),
        patch.object(Cloud, "assistant_flags", return_value={"jam": True, "ai": True}),
        patch.object(Cloud, "reasons", return_value={10003: {"text": "Test"}}),
        patch.object(Cloud, "parts", return_value=file),
        patch.object(Cloud, "skipped", side_effect=reply),
        patch.object(Cloud, "skip", new_callable=AsyncMock) as send,
        patch.object(runtime, "Broker") as broker,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        rt = entry.runtime_data
        rt.broker = broker.return_value
        rt.broker.routes = {("20030", "fixture"): pid}
        rt._mqtt_event("ready")
        registry = er.async_get(hass)
        status = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        entities = [e for e in er.async_entries_for_config_entry(registry, entry.entry_id) if e.domain == "update"]
        assert len(entities) == 3
        fw = registry.async_get_entity_id("update", DOMAIN, f"{entry.entry_id}_{pid}_fw_version")
        assert hass.states.get(fw).state == "on"
        from homeassistant.components.update import UpdateEntityFeature
        assert hass.states.get(fw).attributes["supported_features"] == (UpdateEntityFeature.PROGRESS | UpdateEntityFeature.INSTALL)
        rt._mqtt_event("report", pid, {"wb_ota_printer": Reading("download:21")}, "ota")
        assert hass.states.get(fw).attributes["update_percentage"] == 21
        item = rt.hardware_view(pid)
        assert item["items"]["camera_light"]["locked"] == "ai"
        assert item["printing"]
        client = await hass_ws_client(hass)
        seq = 0

        async def ws(action, success=True, **extra):
            nonlocal seq
            seq += 1
            await client.send_json({"id": seq, "type": "anyprinthub/assistant", "action": action,
                                    "entity_id": status, **extra})
            result = await client.receive_json()
            assert result["success"] is success, result
            return result.get("result")

        export = await ws("diagnostics")
        assert export["events"][-1]["error_code"] == 10003
        assert not any(x in json.dumps(export) for x in (pid, job["gcode_name"], row["key"], entry.data["token"]))
        file["firmware_support_skip"] = 0
        assert (await ws("inspect"))["reason"] == "firmware"
        file["firmware_support_skip"] = 1
        view = await ws("inspect")
        assert view["skipped"] == [1]
        args = {"revision": view["revision"], "indices": [0]}
        await ws("skip", False, confirmed=False, **args)
        await ws("skip", False, confirmed=True, revision=view["revision"], indices=[0, 2])
        await ws("skip", False, confirmed=True, **args)
        view = await ws("inspect")
        prior.clear()
        await ws("skip", False, confirmed=True, revision=view["revision"], indices=[0])
        prior.append("b")
        view = await ws("inspect")
        job["taskid"] = 10
        await ws("skip", False, confirmed=True, revision=view["revision"], indices=[0])
        send.assert_not_awaited()
        job["taskid"] = 9
        await rt._sync_account()
        view = await ws("inspect")
        assert (await ws("skip", confirmed=True, revision=view["revision"], indices=[0]))["sent"]
        send.assert_awaited_once_with(pid, ["a", "b"])
        home.clear()
        home.update(cleared=True, heads=1)
        rt._confirm(pid)
        await rt._sync_account()
        rt._notify()
        assert "issue" not in rt.snapshot(pid)[1]["workbench"]
        rt._mqtt_event("report", pid, report({"type": "print", "action": "tip", "code": 10500}, "20030"), "print")
        assert rt.snapshot(pid)[1]["workbench"]["issue"]["code"] == 10500
        await rt._sync_account()
        rt._notify()
        assert "issue" not in rt.snapshot(pid)[1]["workbench"]
        await hass.config_entries.async_unload(entry.entry_id)


async def test_workbench_status_gating_and_archive(hass, app):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    options = {"mqtt_consent": CONSENT_VERSION, **{"query_" + key: True for key in config_flow.QUERIES}}
    hass.config_entries.async_update_entry(entry, options=options)
    row = {"device_status": 1, "machine_type": 20030, "key": "fixture",
           "is_printing": 1, "type_function_ids": [22]}
    home = {"features": ["calibration_support"], "heads": 1, "curr_nozzle_temp": 19,
            "print_count": 8, "reason": 55, "has_camera": True}
    job = {"id": 8, "taskid": 8, "printer_id": pid, "print_status": 2, "print_time": 12}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: dict(row, key="other", device_status=2)}),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "project_page", return_value=[job]),
        patch.object(Cloud, "projects", return_value={}),
        patch.object(Cloud, "overview", new=AsyncMock(return_value=home)),
        patch.object(Cloud, "profile_choices", new=AsyncMock(return_value={"nozzle_selection": ["steel_04"]})),
        patch.object(Cloud, "task_detail", new=AsyncMock(return_value={"layer_count": 14})) as detail,
        patch.object(Cloud, "reasons", return_value={55: {"text": "Test"}}),
        patch.object(Cloud, "query_status", new_callable=AsyncMock) as status,
        patch.object(Cloud, "query_lights", new_callable=AsyncMock) as light,
        patch.object(Cloud, "adjust", new_callable=AsyncMock) as switch,
        patch.object(runtime, "valid_cache", return_value=b"synthetic"),
        patch.object(runtime, "Broker") as broker,
    ):
        broker.return_value.routes = {("20030", "fixture"): pid, ("20030", "other"): other}
        assert await hass.config_entries.async_setup(entry.entry_id)
        rt = entry.runtime_data
        rt._mqtt_event("subscribing")
        assert not rt._query_targets()
        view = rt.snapshot(pid)[1]
        assert view["workbench"]["issue"]["de"]["text"] == "Test"
        assert view["nozzle_temperature"] == 19
        assert view["device_profile"]["camera"] is True
        assert "workbench" not in rt.snapshot(other)[1]
        rt._mqtt_event("ready")
        await hass.async_block_till_done()
        assert {c.args for c in status.await_args_list} == {(pid, name) for name in config_flow.QUERIES}
        assert status.await_count == len(config_flow.QUERIES)
        with pytest.raises(ValueError):
            await rt.refresh_material(pid)
        rt._queried[pid, "material"] -= 21
        await rt.refresh_material(pid)
        status.assert_awaited_with(pid, "material")
        observed = []
        hass.bus.async_listen("anyprinthub_print", lambda event: observed.append(event.data))
        for phase in ("printing", "printing", "paused", "printing", "finished", "finished", "printing", "failed"):
            rt.values[pid]["job_state"] = Reading(phase)
            rt._notify()
            await hass.async_block_till_done()
        assert [event["type"] for event in observed] == ["started", "paused", "resumed", "finished", "started", "failed"]
        assert all(set(event) == {"type", "entity_id"} for event in observed)
        assert [row["type"] for row in rt.notices[pid][:6]] == [e["type"] for e in reversed(observed)]
        assert all(set(row) == {"type", "sequence", "at"} for row in rt.notices[pid][:6])
        rt.values[pid].pop("job_state")
        rt._notify()
        now = time.monotonic()
        assert not rt._next_query(now + 35)
        rt._busy.add(pid)
        assert rt._next_query(now + 35) == (pid, "temperatures")
        assert rt._next_query(now + 35) == (pid, "fans")
        assert not rt._next_query(now + 35)
        rt._busy.clear()
        light.assert_not_awaited()
        switch.assert_not_awaited()
        rt._mqtt_event("report", pid, {"wb_calibration": Reading("running"), "wb_step": Reading("auto_leveling")},
                       "calibration")
        assert rt.snapshot(pid)[1]["workbench"]["step"] == "auto_leveling"
        rt._mqtt_event("report", pid, {"wb_calibration": Reading("completed")}, "calibration")
        assert "step" not in rt.snapshot(pid)[1]["workbench"]
        await rt.history.sync()
        await rt.history.enricher
        data = await rt.history.read(pid, 1)
        assert data["jobs"][0]["slicer"]["layer_count"] == 14
        assert not (await rt.history.read(other, 1))["jobs"]
        await rt.history.sync()
        await hass.async_block_till_done()
        detail.assert_awaited_once()
        rt._mqtt_event("disconnected")
        assert not rt._query_targets()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_modes_and_optional_file_names(hass):
    from types import SimpleNamespace
    from custom_components.anyprinthub.file_manager import FileManager

    rt = runtime.Runtime.__new__(runtime.Runtime)
    options = {}
    rt.entry = SimpleNamespace(options=options)
    rt._busy, rt.broker, rt.manual_mqtt = set(), None, False
    values = {"printer_online": SimpleNamespace(value="off")}
    rt.values, rt.current = {"demo": values}, lambda _: values
    rt._notify = lambda: None
    assert rt._mqtt_wanted()
    for mode in ("print", "drying", "online", "never"):
        options["mqtt_mode"] = mode
        assert not rt._mqtt_wanted()
    values["printer_online"].value = "on"
    options["mqtt_mode"] = "online"
    assert rt._mqtt_wanted()
    options["mqtt_mode"] = "drying"
    assert not rt._mqtt_wanted()
    values[runtime.DRYING_KEYS[1]] = SimpleNamespace(active=True)
    assert rt._mqtt_wanted()
    options["mqtt_mode"] = "print"
    assert not rt._mqtt_wanted()
    rt._busy.add("demo")
    assert rt._mqtt_wanted()
    options["mqtt_mode"] = "never"
    assert not rt._mqtt_wanted()
    fm = FileManager(rt)
    listing = SimpleNamespace(source="usb", path="/", more=False, items={
        i: dict(name=f"test{i}.gcode", folder=i==0) for i in range(104)})
    fm.remember_count("demo", listing)
    assert "file_names" not in fm.counts["demo", "usb"]
    options["file_names"] = True
    fm.remember_count("demo", listing)
    shown = fm.counts["demo", "usb"]
    assert shown["files"] == 103 and len(shown["file_names"]) == 100 and shown["truncated"]
    assert shown["file_names"][0] == "test1.gcode"
    assert len(shown["file_info"]) == 100 and shown["info_truncated"]
    assert shown["file_info"][0] == dict(name="test0.gcode", path="/", size_mb=None, is_dir=True)
    listing.source = "cloud"
    listing.items = {1:dict(name="demo", folder=False, size=1500000, _id=42, _url="private")}
    fm.remember_count("demo", listing)
    assert fm.counts["demo", "cloud"]["file_info"] == [dict(name="demo", size_mb=1.5, id=42)]


async def test_mqtt_print_only_follows_selected_cloud_printers(hass, app):
    entry = fixture_entry(hass)
    hass.config_entries.async_update_entry(entry, options={"mqtt_consent": CONSENT_VERSION, "print_only": True})
    row = {"device_status": 1, "machine_type": 20029, "key": "fixture", "is_printing": 1}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={"991111": row, "3": {**row, "is_printing": 2}}),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "projects", return_value={}),
        patch.object(runtime, "valid_cache", return_value=b"synthetic"),
        patch.object(runtime, "Broker") as broker,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        assert active.mqtt_status == "idle"
        broker.assert_not_called()
        for printing in (2, 1):
            row["is_printing"] = printing
            active._last_poll = None
            await active._tick(None)
        broker.return_value.start.assert_called_once()
        assert active._idle_since is not None
        active._idle_since -= 901
        active._last_poll = None
        await active._tick(None)
        broker.return_value.stop.assert_called_once()
        assert active.mqtt_status == "idle"
        await active.manage_mqtt(manual=True)
        assert active.manual_mqtt and broker.call_count == 2
        await active.manage_mqtt()
        with pytest.raises(HomeAssistantError):
            await active.manage_mqtt()
        assert broker.call_count == 3
        active._mqtt_event("ready")
        active._mqtt_event("slice_report")
        assert (await async_get_config_entry_diagnostics(hass, entry))["last_slice_report"]
        await active.manage_mqtt(manual=False)
        assert not active.manual_mqtt
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_print_control_rechecks_job_and_never_replays_commands(hass, app):
    entry = fixture_entry(hass)
    pid = "991111"
    rows = {pid: {"machine_type": 20029, "key": "fixture", "device_status": 1, "is_printing": 2}}
    job = {"id": 7, "printer_id": pid, "print_status": 1, "pause": 0}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "projects", return_value={pid: job}) as projects,
        patch.object(Cloud, "control", new_callable=AsyncMock) as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        assert active.can_control(pid, "pause_print")
        assert not active.can_control(pid, "resume_print")
        projects.return_value = {pid: {**job, "id": 8}}
        with pytest.raises(HomeAssistantError):
            await active.control(pid, "cancel_print")
        send.assert_not_awaited()
        await active.control(pid, "pause_print")
        with pytest.raises(HomeAssistantError):
            await active.control(pid, "pause_print")
        send.assert_awaited_once_with("pause_print", pid, "8")
        active._mqtt_event("ready")
        active._mqtt_event("report", pid, {"job_state": Reading("finished")})
        active._mqtt_event("report", pid, {"job_state": Reading("preheating")})
        assert active.current(pid)["job_state"].value == "finished"
        assert not active.can_control(pid, "cancel_print")
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_job_sensors_and_confirmed_outcome_without_final_mqtt(hass, app):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    rows = {pid: {"machine_type": 20030, "key": "fixture", "device_status": 1, "is_printing": 2},
            other: {"machine_type": 20024, "device_status": 1, "is_printing": 1}}
    job = {"id": 7, "printer_id": pid, "print_status": 1, "pause": 0, "progress": 0, "taskid": 77,
           "gcode_name": "demo/cube.3mf", "remain_time": 30, "print_time": 0, "print_speed_pct": 120,
           "print_speed_mode": 2, "print_speed_model_des": [{"print_speed_mode": 2, "title": "Fast"}],
           "curr_layer": 0, "total_layers": 88}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value=rows),
        patch.object(Cloud, "projects", side_effect=lambda *a, **k: {pid: job.copy()}) as projects,
        patch.object(Cloud, "info", return_value={"curr_nozzle_temp": 201}),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "control", new_callable=AsyncMock) as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        active._mqtt_event("ready")

        def state(key, printer=pid):
            row = next(e for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
                       if e.unique_id == f"{entry.entry_id}_{printer}_{key}")
            assert not row.disabled
            return hass.states.get(row.entity_id).state

        async def poll():
            await active._sync_account()
            active._notify()
            await hass.async_block_till_done()

        def emit(status, task=77):
            active._mqtt_event("report", pid, report({"type": "print", "action": "start",
                               "state": status, "data": {"taskid": task}}, "20030"))

        assert state("printer_online") == state("job_in_progress") == "on"
        assert state("job_name") == "cube.3mf" and state("job_name", other) == "unknown"
        assert state("job_speed_mode") == "Fast" and state("print_speed_pct") == "120"
        assert state("job_eta") != "unknown" and state("job_current_layer") == "0"
        assert state("job_total_layers") == "88" and state("job_progress") == "0"
        assert state("job_state", other) == "idle" and state("job_in_progress", other) == "off"
        assert "cube" not in json.dumps(await async_get_config_entry_diagnostics(hass, entry))
        emit("finished", 21)
        assert state("job_state") == "printing"
        active._mqtt_event("report", pid, report({"type": "print", "action": "update", "state": "updated",
                           "data": {"taskid": 77, "settings": {"aux_fan_speed_pct": 0, "box_fan_level": 2}}},
                           "20030"))
        await hass.async_block_till_done()
        assert state("aux_fan_speed_pct") == "0" and state("box_fan_level") == "2"
        emit("paused")
        assert state("job_is_paused") == "on" and state("job_eta") == "unknown"
        emit("resumed")
        assert state("job_state") == "printing"
        active._mqtt_event("report", pid, report({"type": "multiColorBox", "action": "getInfo",
            "state": "success", "data": {"multi_color_box": [{"id": 0, "temp": 33, "humidity": 0,
            "model_id": 40002, "drying_status": {"status": 1, "remain_time": 30, "target_temp": 50}}]}}, "20030"))
        await hass.async_block_till_done()
        assert state("ace_humidity") == "0" and state("dry_status_is_drying") == "on"
        assert float(state("dry_status_target_temperature")) == 50
        active._mqtt_event("disconnected")
        rows[pid]["is_printing"] = 1
        await poll()
        assert state("job_complete") != "on"
        job["print_status"] = 2
        await poll()
        assert projects.await_args.kwargs["details_for"] == set()
        assert state("job_complete") == "on" and state("job_in_progress") == "off"
        assert state("last_job_result") == "finished"
        count = projects.await_count
        await poll()
        assert projects.await_count == count and state("job_complete") == "on"
        rows[pid]["is_printing"] = 2
        job.update(id=8, taskid=88, print_status=1, gcode_name="second.3mf")
        await poll()
        assert state("job_name") == "second.3mf" and state("job_complete") == "off"
        active._mqtt_event("ready")
        emit("finished")
        assert state("job_state") == "printing"
        emit("failed", 88)
        assert state("job_failed") == "on" and state("job_cancelled") == "off"
        job.update(id=9, taskid=99)
        await poll()
        emit("stopped", 99)
        assert state("job_cancelled") == "on" and state("job_failed") == "off"
        active._mqtt_event("report", pid, {"printer_online": Reading("off")})
        assert state("printer_online") == "off" and state("job_name") == "unavailable"
        assert state("dry_status_is_drying") == "unavailable"
        send.assert_not_awaited()
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert not active.listeners


async def test_device_profiles_resin_firmware_and_reappearing_accessories(hass, app):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    row = {"device_status": 1, "key": "fixture", "model": "Anycubic Kobra X", "machine_type": 20030,
           "version": {"firmware_version": "1.0.0"}, "type_function_ids": [22, 2006]}
    rack = {"id": -1, "slots": []}
    ace = {"id": 0, "temp": 28, "slots": [], "model_id": 40002, "humidity": 0}
    row["multi_color_box"] = [rack]
    resin = {"device_status": 1, "is_printing": 2, "model": "Anycubic M7 Pro", "type_function_ids": [3, 35],
             "curr_nozzle_temp": 0, "multi_color_box": [{"id": 0, "slots": []}]}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: resin}),
        patch.object(Cloud, "projects", return_value={other: {"id": 5, "print_status": 1, "on_time": 2.5}}),
        patch.object(Cloud, "info", side_effect=lambda key: {"multi_color_box": rack} if key == pid else
                     {"base": {"material_type": "Resin"}}),
        patch.object(Cloud, "hardware", return_value={}) as hardware,
        patch.object(Cloud, "control", new_callable=AsyncMock) as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        registry = er.async_get(hass)

        def entity(key, printer=pid):
            return next((e for e in er.async_entries_for_config_entry(registry, entry.entry_id)
                         if e.unique_id == f"{entry.entry_id}_{printer}_{key}"), None)

        def val(key, printer=pid):
            return hass.states.get(entity(key, printer).entity_id).state

        def device():
            return dr.async_get(hass).async_get(entity("printer_status").device_id)

        async def poll():
            active._details.clear()
            await active._sync_account()
            active._notify()
            await hass.async_block_till_done()

        assert device().model == "Kobra X" and device().model_id == "20030" and device().sw_version == "1.0.0"
        assert val("material_rack_spools") == "active" and not entity("ace_spools")
        assert not entity("job_on_time") and val("job_on_time", other) == "2.5"
        assert all(entity(k, other) is None for k in ("curr_nozzle_temp", "fan_speed_pct", "material_rack_spools",
                                                        "ace_spools", "target_hotbed_temp", "print_speed_pct"))
        assert "nozzle_temperature" not in active.snapshot(other)[1]
        assert "filament" not in active.snapshot(other)[1]
        assert active.snapshot(pid)[1]["device_profile"]["slots"] == 4
        row["multi_color_box"] = [rack, ace]
        await poll()
        assert val("ace_humidity") == "0" and val("ace_spools") == "active"
        eid = entity("ace_spools").entity_id
        active._mqtt_event("ready")
        active._mqtt_event("report", pid, report({"type": "peripherie", "action": "query", "state": "done",
                           "data": {"camera": "1", "udisk": False, "usb_path": "private"}}, "20030"))
        active._mqtt_event("report", pid, {"ace_current_temperature": Reading("32", "°C")})
        assert active.snapshot(pid)[1]["device_profile"]["camera"] is True
        assert active.snapshot(pid)[1]["device_profile"]["slots"] == 7
        assert "private" not in json.dumps(await async_get_config_entry_diagnostics(hass, entry))
        row["multi_color_box"] = [rack]
        await poll()
        assert val("ace_spools") == val("ace_current_temperature") == "unavailable"
        assert "ace_temperature" not in active.snapshot(pid)[1]
        row.update(version={"firmware_version": "1.0.1"}, type_function_ids=[37], multi_color_box=[ace, rack])
        await poll()
        assert device().sw_version == "1.0.1"
        assert hardware.await_count == 2
        assert active.snapshot(pid)[1]["device_profile"]["functions"] == ["auto_leveler"]
        assert "camera" not in active.snapshot(pid)[1]["device_profile"]
        assert val("ace_spools") == "active" and entity("ace_spools").entity_id == eid
        row["device_status"] = 2
        await poll()
        assert val("ace_spools") == "unavailable"
        assert "units" not in active.snapshot(pid)[1]["device_profile"]
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entity("ace_spools").entity_id == eid and val("ace_spools") == "unavailable"
        send.assert_not_awaited()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_panel_multiple_accounts_and_collision(hass, app):
    from custom_components.anyprinthub.frontend import register_panel, remove_panel
    first = fixture_entry(hass)
    second = fixture_entry(hass, "43")
    hass.data.setdefault(DOMAIN, {})["card_lock"] = asyncio.Lock()
    frontend.async_register_built_in_panel(hass, "other", frontend_url_path=DOMAIN)
    panels = hass.data[frontend.DATA_PANELS]
    original = panels[DOMAIN]
    await asyncio.gather(register_panel(hass, first), register_panel(hass, second))
    path = "anyprinthub-dashboard"
    assert panels[path].sidebar_title == "AnyPrintHub"
    assert panels[path].config["_panel_custom"]["name"] == "anyprinthub-panel"
    remove_panel(hass, first)
    assert path in panels
    remove_panel(hass, second)
    assert path not in panels and panels[DOMAIN] is original
    frontend.async_remove_panel(hass, DOMAIN)


async def test_history_and_image_lifecycle(hass, app, hass_ws_client):
    from io import BytesIO
    from unittest.mock import MagicMock
    from PIL import Image
    from homeassistant.components.image import async_get_image
    from custom_components.anyprinthub.image import allowed_image, thumbnail

    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    row = {"device_status": 1, "key": "fixture", "model": "Kobra 3", "is_printing": 2}
    job = {"printer_id": pid, "id": 13, "print_status": 1, "img": "https://cdn.anycubic.com/test.png"}
    for url in ("http://cdn.anycubic.com/test", "https://cdn.anycubic.com.invalid/img",
                "https://127.0.0.1/test", "https://anycubic.com:9443/test", "data:test", None):
        assert not allowed_image(url)
    assert thumbnail(b"<svg></svg>") is None
    history = [
        dict(job, id=12, print_status=2, gcode_name="folder/cube.gcode", print_time=15, material="7g"),
        dict(job, id=11, printer_id=other, print_status=3, gcode_name="excluded.gcode"),
        dict(job, print_status=2, gcode_name="excluded.gcode"),
        dict(job, id=10, print_status=3, gcode_name="excluded.gcode", delete=1),
    ]
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: {"device_status": 0}}),
        patch.object(Cloud, "projects", side_effect=lambda *a, **k: {pid: job.copy()}),
        patch.object(Cloud, "project_page", return_value=history) as pages,
        patch("custom_components.anyprinthub.history.History._pictures", new_callable=AsyncMock),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "control", new_callable=AsyncMock) as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        client = await hass_ws_client(hass)
        active = entry.runtime_data
        registry = er.async_get(hass)
        status = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        image = registry.async_get_entity_id("image", DOMAIN, f"{entry.entry_id}_{pid}_job_image_url")

        async def poll():
            await active._sync_account()
            active._notify()
            await hass.async_block_till_done()

        await poll()
        assert hass.states.get(status).attributes["job_image_entity"] == image
        assert hass.states.get(image).state not in ("unknown", "unavailable")
        assert "test.png" not in str(hass.states.get(status).attributes)
        assert "test.png" not in str(hass.states.get(image).attributes)
        stream = BytesIO()
        Image.new("RGB", (4, 4), (0, 100, 100)).save(stream, "PNG")

        async def chunks(size):
            yield stream.getvalue()

        response = MagicMock(status=200, content_length=None)
        response.content.iter_chunked = chunks
        with patch.object(active.session, "get") as get:
            get.return_value.__aenter__.return_value = response
            data = await async_get_image(hass, image)
            assert data.content_type == "image/png" and data.content.startswith(b"\x89PNG")
            assert (await async_get_image(hass, image)).content == data.content
            get.assert_called_once()
            assert get.call_args.kwargs["allow_redirects"] is False
            assert "headers" not in get.call_args.kwargs
        pages.assert_not_called()
        await active.history.sync()
        for seq, target, valid in ((1, image, False), (2, status, True), (3, status, True)):
            await client.send_json({"id": seq, "type": "anyprinthub/history", "entity_id": target})
            msg = await client.receive_json()
            assert msg["success"] is valid
            if valid:
                assert msg["result"] == {"jobs": [{"name": "cube.gcode", "result": "finished", "minutes": 15,
                                                    "amount": 7, "unit": "g", "estimated": False}], "more": False,
                                         "total": None, "saved": 1, "sync": "ready"}
        for seq, target, valid in ((4, image, False), (5, status, True)):
            await client.send_json({"id": seq, "type": "anyprinthub/history", "entity_id": target, "statistics": True})
            msg = await client.receive_json()
            assert msg["success"] is valid
            if valid:
                stats = msg["result"]
                assert stats["totals"]["grams"] == 7 and stats["totals"]["timed"] == 1
                assert stats["results"] == {"finished": 1, "failed": 0, "cancelled": 0}
                assert stats["months"] == [] and "cube.gcode" not in str(stats)
        pages.assert_awaited_once_with(1)
        job.update(id=14, img=None)
        await poll()
        assert hass.states.get(image).state == "unavailable"
        with pytest.raises(HomeAssistantError):
            await async_get_image(hass, image)
        send.assert_not_awaited()
        await client.close()
        await hass.config_entries.async_unload(entry.entry_id)


async def test_archive_survives_reload_cloud_failure_and_matching_mqtt(hass, app):
    from custom_components.anyprinthub import archive

    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    row = {"device_status": 1, "key": "fixture", "model": "Kobra 3", "is_printing": 2, "print_count": 8}
    job = {"printer_id": pid, "id": 13, "taskid": 23, "print_status": 1, "print_time": 14,
           "gcode_name": "demo/cube.gcode", "material": "4g"}
    cloud_jobs = [dict(job, id=12, taskid=22, print_status=2,
                       img="https://cdn.anycubic.com/test.png?excluded"), dict(job)]
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: {"device_status": 1, "print_count": 5}}),
        patch.object(Cloud, "projects", side_effect=lambda *a, **k: {pid: job.copy()}),
        patch.object(Cloud, "project_page", return_value=cloud_jobs) as pages,
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "control", new_callable=AsyncMock) as send,
        patch("custom_components.anyprinthub.image.load_picture", return_value=b"synthetic-image") as download,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        active = entry.runtime_data
        history = active.history
        history.timer.cancel()
        history._launch()
        await history.importer
        await history.downloader
        await history.sync()
        await hass.async_block_till_done()
        download.assert_awaited_once()
        data = await history.read(pid, 1)
        assert data["total"] == 8 and data["saved"] == 1
        assert data["jobs"][0]["thumbnail"]
        assert (await history.read(other, 1))["saved"] == 0
        assert (await history.read(other, 1))["total"] == 5
        active._mqtt_event("ready")
        active._mqtt_event("report", pid, report({"type": "print", "state": "finished",
                                                "data": {"taskid": 999}}, "20024"))
        await hass.async_block_till_done()
        assert (await history.read(pid, 1))["saved"] == 1
        active._mqtt_event("report", pid, report({"type": "print", "state": "finished",
                                                "data": {"taskid": 23, "print_time": 25}}, "20024"))
        await hass.async_block_till_done()
        data = await history.read(pid, 1)
        assert data["saved"] == 2 and data["jobs"][0]["minutes"] == 25
        assert data["jobs"][0]["amount"] == 4 and data["jobs"][0]["name"] == "cube.gcode"
        cloud_jobs[-1].update(print_status=2, print_time=25)
        await history.sync()
        assert (await history.read(pid, 1))["saved"] == 2
        row.update(is_printing=1, print_count=9)
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        new_history = entry.runtime_data.history
        assert new_history is not history and history.timer.cancelled()
        pages.side_effect = CloudError()
        await new_history.sync()
        data = await new_history.read(pid, 1)
        assert data["sync"] == "offline" and data["saved"] == 2 and data["total"] == 9
        assert any(j.get("thumbnail") for j in data["jobs"])
        assert "excluded" not in str(data)
        assert b"excluded" not in await hass.async_add_executor_job(new_history.path.read_bytes)
        assert (await hass.async_add_executor_job(
            archive.page, new_history.path, archive.fingerprint("43", pid), 1))["saved"] == 0
        send.assert_not_awaited()
        await hass.config_entries.async_unload(entry.entry_id)


async def test_history_import_multiple_pages_and_local_paging(hass, app):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    rows = [{"printer_id": pid, "id": i, "print_status": 2, "gcode_name": "cube.gcode"}
            for i in range(1, 54)]
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: {"device_status": 1}, other: {"device_status": 0}}),
        patch.object(Cloud, "project_page", side_effect=lambda page: rows[:50] if page == 1 else rows[49:]) as pages,
        patch.object(Cloud, "info", return_value={}),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        history = entry.runtime_data.history
        await history.sync()
        assert pages.await_count == 2
        first = await history.read(pid, 1)
        assert first["saved"] == 53 and first["more"] and len(first["jobs"]) == 12
        last = await history.read(pid, 5)
        assert not last["more"] and len(last["jobs"]) == 5
        rows.clear()
        await history.sync()
        assert (await history.read(pid, 1))["saved"] == 53
        await hass.config_entries.async_unload(entry.entry_id)


async def test_kobra_x_slot_profiles_follow_physical_inlet(hass, app, hass_ws_client):
    from custom_components.anyprinthub import materials
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    hass.config_entries.async_update_entry(entry, options={"mqtt_consent": CONSENT_VERSION,
                                                           "allow_material_profiles": True})
    slots = [{"index": n, "status": 5, "color": [1, 2, 3], "type": "PLA", "brand_name": "anycubic",
              "color_group": [[1, 2, 3, 255]], "icon_type": 0, "edit_status": 1} for n in range(4)]
    slots[1]["edit_status"] = 0
    slots[2]["status"] = 4
    rack = {"id": -1, "loaded_slot": -1, "slots": slots}
    ace = {"id": 0, "status": 1, "slots": [dict(slots[0])]}
    boxes = [rack, ace]
    row = {"device_status": 1, "machine_type": 20030, "key": "fixture", "is_printing": 1, "multi_color_box": boxes}
    writes = []

    async def command(target, data):
        assert target == pid
        box, = data["multi_color_box"]
        item, = box["slots"]
        writes.append((box["id"], item["index"]))
        assert box["id"] == -1
        slots[item["index"]].update(item)

    def home(*args):
        return {"heads": 1, "_slots": materials.shelf({"material_shelves": {"multi_color_box": boxes}})}

    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row}),
        patch.object(Cloud, "info", return_value={"version": {"firmware_version": "1.0"}}),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "projects", return_value={}),
        patch.object(Cloud, "overview", side_effect=home),
        patch.object(Cloud, "set_slot_profile", side_effect=command),
        patch.object(runtime, "valid_cache", return_value=b"synthetic"),
        patch.object(runtime, "Broker") as broker,
    ):
        broker.return_value.routes = {("20030", "fixture"): pid}
        assert await hass.config_entries.async_setup(entry.entry_id)
        rt = entry.runtime_data
        rt._mqtt_event("ready")
        await hass.async_block_till_done()
        entity = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        client = await hass_ws_client(hass)
        seq = 0

        async def ws(slot, success=True, **extra):
            nonlocal seq
            seq += 1
            await client.send_json({"id": seq, "type": "anyprinthub/preferences", "group": "slot",
                                    "entity_id": entity, "action": "apply" if extra else "read",
                                    "box": -1, "slot": slot, **extra})
            result = await client.receive_json()
            assert result["success"] is success, result
            return result.get("result")

        async def refresh():
            rt._confirm(pid)
            await rt._sync_account()
            rt._notify()
            await hass.async_block_till_done()

        gradient = {"brand": "anycubic", "material": "PLA High Speed", "icon": 1,
                    "colors": [[0, 0, 0, 255], [255, 255, 255, 255]]}
        assert "revision" in await ws(1)
        assert (await ws(2))["reason"] == "readonly"
        await ws(3, False)
        await ws(4, False)
        slots[2]["status"] = 5
        await refresh()
        token = (await ws(3))["revision"]
        assert (await ws(3, revision=token, confirmed=True, profile=gradient))["verified"]
        await ws(3, False, revision=token, confirmed=True, profile=gradient)
        boxes.remove(ace)
        await refresh()
        token = (await ws(4))["revision"]
        boxes.append(ace)
        await ws(4, False, revision=token, confirmed=True, profile=gradient)
        assert writes == [(-1, 2)]
        boxes.remove(ace)
        await refresh()
        token = (await ws(4))["revision"]
        clear = dict(gradient, icon=0, colors=[[255, 255, 255, 0]])
        assert (await ws(4, revision=token, confirmed=True, profile=clear))["verified"]
        assert writes == [(-1, 2), (-1, 3)]
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_ace_permissions_presets_dual_box_and_changed_state(hass, app, hass_ws_client):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    rack = {"id": -1, "loaded_slot": -1, "status": 1, "slots": [{"index": 3, "status": 5}]}
    first = {"id": 0, "status": 1, "auto_feed": 0, "loaded_slot": -1, "model": "ACE 1 Pro",
             "slots": [{"index": 0, "status": 5, "edit_status": 0}], "drying_status": {"status": 1}}
    second = {"id": 1, "status": 1, "auto_feed": 1, "loaded_slot": -1,
              "slots": [{"index": 2, "status": 5, "type": "PLA", "edit_status": 1}], "drying_status": {"status": 0}}
    row = {"machine_type": 20030, "key": "fixture", "device_status": 1, "is_printing": 1,
           "multi_color_box": [second, rack, first]}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: {"device_status": 2}}),
        patch.object(Cloud, "info", return_value={"multi_color_box": rack}),
        patch.object(Cloud, "projects", return_value={}),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "ace_control", new_callable=AsyncMock) as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        client = await hass_ws_client(hass)
        active = entry.runtime_data
        registry = er.async_get(hass)
        status = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        entities = [e for e in er.async_entries_for_config_entry(registry, entry.entry_id)
                    if "drying_start_preset_" in e.unique_id or e.unique_id.endswith(("runout_refill", "drying_stop"))]
        assert len(entities) == 12 and all(e.disabled for e in entities)

        def view():
            return hass.states.get(status).attributes.get("ace_control", {})

        async def poll():
            active._confirm(pid)
            await active._sync_account()
            active._notify()
            await hass.async_block_till_done()

        seq = 0

        async def request(action, args, success=True, **extra):
            nonlocal seq
            seq += 1
            msg = {"id": seq, "type": "anyprinthub/ace", "entity_id": status, "box": 1, "action": action,
                   "revision": view()["revision"], "confirmed": True, "args": args, **extra}
            await client.send_json(msg)
            response = await client.receive_json()
            assert response["success"] is success, response
            await hass.async_block_till_done()

        assert set(view()["boxes"]) == {"0", "1"}
        assert "edit" not in view()["boxes"]["0"] and view()["boxes"]["1"]["edit"] == [3]
        assert view()["boxes"]["0"]["stop"] and view()["boxes"]["1"]["dry"]
        from custom_components.anyprinthub.button import DryButton
        from custom_components.anyprinthub.switch import Refill
        switch = Refill(entry, pid, "secondary_multi_color_box_runout_refill")
        switch._refresh()
        assert switch.available and switch.is_on
        button = DryButton(entry, pid, "secondary_drying_start_preset_2")
        button._refresh()
        assert not button.available
        original = view()["revision"]
        dry = {"temperature": 45, "minutes": 180}
        for n in range(1, 5):
            await request("preset", {"number": n, "setting": dry})
        assert view()["presets"] == [dry] * 4
        button._refresh()
        assert button.available
        async with active._lock:
            with pytest.raises(HomeAssistantError):
                await button.async_press()
        with pytest.raises(HomeAssistantError):
            await active.control_ace(pid, 1, "dry", dry, view()["revision"], lambda: False)
        await request("dry", dry, False, revision=original)
        await request("dry", dry, False, confirmed=False)
        await request("dry", dry, False, entity_id="sensor.other")
        await request("dry", dry, False, box=-1)
        await request("feed", {"slot": 10}, False)
        await request("retract", {"slot": 3}, False)
        await request("refill", {"enabled": True}, False)
        second["slots"][0]["type"] = "ABS"
        await request("feed", {"slot": 3}, False)
        send.assert_not_awaited()
        await request("feed", {"slot": 3})
        send.assert_awaited_once_with(pid, "feed", 1, {"slot": 3})
        assert view()["waiting"] == 1
        await request("feed", {"slot": 3}, False)
        await request("finish", {"slot": 3}, False, box=0)
        second["loaded_slot"] = 2
        await poll()
        assert "waiting" not in view()
        await request("finish", {"slot": 3})
        assert view()["boxes"]["1"]["retract"] == [3]
        first["loaded_slot"] = 0
        await poll()
        assert all("retract" not in v for v in view()["boxes"].values())
        first["loaded_slot"] = -1
        await poll()
        await request("retract", {"slot": 3})
        second["loaded_slot"] = -1
        await poll()
        await request("refill", {"enabled": False})
        assert hass.states.get(status).attributes["filament"]["secondary_ace_spools"]["auto_feed"] is True
        second["auto_feed"] = 0
        await poll()
        assert "waiting" not in view()
        switch._refresh()
        assert switch.available and not switch.is_on
        button._refresh()
        await button.async_press()
        send.assert_awaited_with(pid, "dry", 1, dry)
        second["drying_status"] = {"status": 1, "target_temp": 45}
        row["is_printing"] = 2
        await poll()
        assert view()["boxes"] == {"0": {"stop": True}, "1": {"stop": True}}
        await request("feed", {"slot": 3}, False)
        await request("stop", {})
        send.assert_awaited_with(pid, "stop", 1, {})
        assert send.await_count == 6
        row["multi_color_box"] = [rack]
        await poll()
        assert not view()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_camera_receiver_discovery(hass):
    from types import SimpleNamespace
    from custom_components.anyprinthub import camera_relay as relay

    assert await relay.discover(hass) == ("unsupported", None)
    addons = AsyncMock()
    info = SimpleNamespace(slug=relay.SLUG, state="started", ip_address=relay.NETWORK[10])
    addons.addon_info.return_value = info
    components = hass.config.components
    components.add("hassio")
    try:
        store = AsyncMock()
        with patch("homeassistant.components.hassio.get_supervisor_client",
                   return_value=SimpleNamespace(addons=addons, store=store)), patch.object(relay.aiohttp, "ClientSession") as client:
            addons.list.return_value = [SimpleNamespace(slug="untrusted_anyprinthub_camera")]
            assert await relay.discover(hass) == ("missing", None)
            addons.list.return_value = [info]
            info.state = "stopped"
            assert await relay.discover(hass) == ("stopped", None)
            info.state = "started"
            info.ip_address = "127.0.0.1"
            assert await relay.discover(hass) == ("unavailable", None)
            client.assert_not_called()
            info.ip_address = relay.NETWORK[10]
            http = client.return_value.__aenter__.return_value = MagicMock()
            response = http.get.return_value.__aenter__.return_value = MagicMock()
            response.status = 200
            response.content_length = len(relay.READY)
            response.read = AsyncMock(return_value=relay.READY)
            assert await relay.discover(hass) == ("ready", f"http://{info.ip_address}:8100")
            info.slug = relay.STORE_SLUG
            store.repository_info.return_value = SimpleNamespace(source="https://example.invalid/other")
            addons.addon_info.reset_mock()
            assert await relay.discover(hass) == ("unavailable", None)
            addons.addon_info.assert_not_called()
            store.repository_info.return_value = SimpleNamespace(source=relay.SOURCE)
            assert await relay.discover(hass) == ("ready", f"http://{info.ip_address}:8100")
            store.repository_info.assert_awaited_with(relay.REPOSITORY)
            response.status = 302
            assert await relay.discover(hass) == ("unavailable", None)
    finally:
        components.remove("hassio")


async def test_camera_requires_explicit_current_printer_and_keeps_secrets_out_of_state(hass, app, hass_ws_client, hass_client):
    import base64

    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    row = {"machine_type": 20030, "key": "fixture", "device_status": 1, "type_function_ids": [22]}
    twin = {"machine_type": 20023, "key": "fixture-two", "device_status": 1, "type_function_ids": [22]}
    agora = dict(appid="fixture", channel="demo", rtc_token="example-video",
                 encryption_key="example-encryption", encryption_mode="AES_128_GCM2",
                 encryption_kdf_salt=base64.b64encode(bytes(range(32))).decode(), client_uid="5")
    reply = {"shengwang": agora, "shengwang_device": {"uid": 6}, "unused": "ignored"}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: twin}),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "projects", return_value={}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "camera_order", return_value=reply) as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        client = await hass_ws_client(hass)
        active = entry.runtime_data
        registry = er.async_get(hass)
        status = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        view = hass.states.get(status).attributes["native_camera"]
        assert not view["legacy"] and not view["detected"]
        assert active.camera_view(other)["legacy"]
        seq = 0

        async def request(**extra):
            nonlocal seq
            seq += 1
            msg = {"id": seq, "type": "anyprinthub/camera", "entity_id": status,
                   "revision": view["revision"], "confirmed": True}
            await client.send_json(dict(msg, **extra))
            return await client.receive_json()

        assert not (await request(confirmed=False))["success"]
        assert not (await request(legacy=True))["success"]
        assert not (await request(revision=active.camera_view(other)["revision"]))["success"]
        async with active._lock:
            assert (await request())["error"]["code"] == "camera_busy"
        active._opening.add(pid)
        assert (await request())["error"]["code"] == "camera_unavailable"
        active._opening.clear()
        send.assert_not_awaited()
        from custom_components.anyprinthub import camera_relay as relay

        http = await hass_client()
        url = relay.CameraView.url
        assert (await (await http.get(url)).json())["state"] == "unsupported"
        assert (await http.post(url)).status == 403
        assert not (await request(receiver=True, legacy=True))["success"]
        assert not (await request(receiver=True, confirmed=False))["success"]
        assert not (await request(receiver=True, revision="a"*32))["success"]
        ticket = (await request(receiver=True))["result"]
        assert set(ticket) == {"transport", "ticket"} and ticket["transport"] == "receiver"
        headers = {"X-Camera-Ticket": ticket["ticket"]}
        assert (await http.post(url, headers=headers)).status == 503
        assert (await http.post(url, headers=headers)).status == 403
        send.assert_not_awaited()
        ticket = (await request(receiver=True))["result"]
        headers = {"X-Camera-Ticket": ticket["ticket"]}
        with (patch.object(relay, "discover", return_value=("ready", "http://receiver.test")),
              patch.object(relay.aiohttp, "ClientSession") as client_factory):
            upstream = client_factory.return_value.__aenter__.return_value = MagicMock()
            response = upstream.post.return_value.__aenter__.return_value = MagicMock()
            response.status = 200
            response.content_type = "video/mp4"
            response.content.iter_chunked.return_value.__aiter__.return_value = [b"video"]
            result = await http.post(url, headers=headers)
            assert result.status == 200 and await result.read() == b"video"
            assert result.headers["Cache-Control"] == "no-store"
            assert upstream.post.call_args.kwargs["allow_redirects"] is False
            assert upstream.post.call_args.kwargs["json"]["transport"] == "agora"
            assert (await http.post(url, headers=headers)).status == 403
            send.assert_awaited_once_with(pid, False)
            assert not hass.data[DOMAIN]["camera_active"] and not hass.data[DOMAIN]["camera_tickets"]
            send.reset_mock()
        result = await request()
        assert result["success"]
        session = result["result"]
        assert session["transport"] == "agora" and session["client_uid"] == 5 and session["printer_uid"] == 6
        assert "unused" not in session
        send.assert_awaited_once_with(pid, False)
        send.return_value = {"shengwang": dict(agora, encryption_kdf_salt="bad")}
        failure = await request()
        assert not failure["success"]
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)
        for item in (diagnostics, failure, hass.states.get(status).attributes):
            assert "example-video" not in str(item) and "example-encryption" not in str(item)
        active.cloud_status = "disconnected"
        assert not (await request())["success"]
        assert send.await_count == 2
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_native_ace_actions(hass, app, hass_read_only_user):
    from homeassistant.core import Context
    from homeassistant.exceptions import Unauthorized
    from homeassistant.helpers.service import _load_services_file
    from homeassistant.loader import async_get_integration
    from custom_components.anyprinthub import services

    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    material = {"index": 2, "status": 5, "type": "PLA", "edit_status": 1}
    unit = {"id": 1, "status": 1, "loaded_slot": -1, "slots": [material]}
    first = {"id": 0, "status": 1, "loaded_slot": -1, "slots": []}
    row = {"machine_type": 20030, "key": "fixture", "device_status": 1, "is_printing": 1,
           "multi_color_box": [unit, first]}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: {"device_status": 2}}),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "projects", return_value={}),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "ace_control", new_callable=AsyncMock) as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        active = entry.runtime_data
        registry = er.async_get(hass)
        status = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        target = dict(device_id=registry.async_get(status).device_id, box_id="1", slot_number=3)
        integration = await async_get_integration(hass, DOMAIN)
        descriptions = await hass.async_add_executor_job(_load_services_file, integration)
        assert len(services.MATERIAL_ACTIONS) == 9
        for key in (*services.MATERIAL_ACTIONS, services.FEED, services.RETRACT):
            assert hass.services.has_service(DOMAIN, key)
            fields = descriptions[key]["fields"]
            assert fields["slot_number"]["selector"]["number"]["max"] == 4
            if key in services.MATERIAL_ACTIONS:
                assert "color_rgb" in fields["color"]["selector"]

        async def call(name, user=None, **data):
            return await hass.services.async_call(DOMAIN, name, {**target, **data},
                                                  blocking=True, return_response=True, context=Context(user_id=user))

        async def poll():
            active._confirm(pid)
            await active._sync_account()
            active._notify()
            await hass.async_block_till_done()

        with pytest.raises(Unauthorized):
            await call(services.FEED, user=hass_read_only_user.id)
        for args in ({"box_id": -1}, {"box_id": True}, {"slot_number": 9}, {"finished": True}, {"slot_number": 2}):
            with pytest.raises(HomeAssistantError):
                await call(services.FEED, **args)
        with pytest.raises(HomeAssistantError):
            await call(services.RETRACT)
        for rgb in ([0, 0, 256], [0, False, 1]):
            with pytest.raises(HomeAssistantError):
                await call("multi_color_box_set_slot_pla", color=rgb)
        send.assert_not_awaited()
        for i, (name, value) in enumerate(services.MATERIAL_ACTIONS.items()):
            rgb = [11, i, 255]
            assert (await call(name, color=rgb))["status"] == "accepted"
            send.assert_awaited_with(pid, "edit", 1, {"slot": 3, "material": value, "color": rgb})
            with pytest.raises(HomeAssistantError):
                await call(services.FEED)
            material.update(type=value, color=rgb)
            await poll()
            assert active.ace_view(pid)["feedback"]["status"] == "confirmed"
            assert (await call(name, color=rgb))["status"] == "already_reported"

        assert (await call(services.FEED))["finish_required"]
        send.assert_awaited_with(pid, "feed", 1, {"slot": 3})
        unit["loaded_slot"] = 2
        await poll()
        with pytest.raises(HomeAssistantError):
            await call(services.FEED, finished=True, slot_number=2)
        assert (await call(services.FEED, finished=True))["action"] == "finish"
        send.assert_awaited_with(pid, "finish", 1, {"slot": 3})
        assert active.ace_view(pid)["feedback"]["status"] == "accepted"
        with pytest.raises(HomeAssistantError):
            await call(services.RETRACT, slot_number=1)
        await call(services.RETRACT)
        send.assert_awaited_with(pid, "retract", 1, {"slot": 3})
        unit["loaded_slot"] = -1
        await poll()
        assert active.ace_view(pid)["feedback"]["action"] == "retract"
        row["is_printing"] = 2
        with pytest.raises(HomeAssistantError):
            await call(services.FEED)
        assert send.await_count == 12
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_native_fdm_actions(hass, app, hass_read_only_user, hass_admin_user):
    """Use HA's service registry, real selectors and permissions, and a simulated cloud."""
    from homeassistant.core import Context
    from homeassistant.exceptions import Unauthorized
    from homeassistant.helpers import config_validation as cv
    from homeassistant.helpers.script import Script
    from homeassistant.helpers.service import _load_services_file
    from homeassistant.loader import async_get_integration
    from homeassistant.helpers.translation import async_get_translations

    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    row = {"machine_type": 20030, "key": "fixture", "device_status": 1, "is_printing": 2}
    offline = {"machine_type": 20021, "key": "other", "device_status": 2}
    job = {"printer_id": pid, "id": 8, "print_status": 1, "pause": 0, "progress": 10,
           "target_nozzle_temp": 210, "target_hotbed_temp": 50, "fan_speed_pct": 35, "print_speed_mode": 1,
           "aux_fan_speed_pct": 10, "box_fan_level": 0,
           "temp": {"limit": {"nozzle_temp_limit": [170, 260], "hotbed_temp_limit": [30, 95]}},
           "print_speed_model_des": [{"title": "Normal", "print_speed_mode": 1}, {"title": "Fast", "print_speed_mode": 4}]}
    cases = (
        ("speed_mode", "speed_mode", 4, "print_speed_mode"),
        ("target_nozzle_temperature", "temperature", 215, "target_nozzle_temp"),
        ("target_hotbed_temperature", "temperature", 55, "target_hotbed_temp"),
        ("fan_speed", "speed", 0, "fan_speed_pct"),
        ("aux_fan_speed", "speed", 100, "aux_fan_speed_pct"),
        ("box_fan_speed", "speed", 2, "box_fan_level"),
    )
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: offline}),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "projects", side_effect=lambda *a, **k: {pid: job.copy()}),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "adjust", new_callable=AsyncMock) as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        active = entry.runtime_data
        registry = er.async_get(hass)

        def device(printer):
            sensor = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{printer}_printer_status")
            return registry.async_get(sensor).device_id

        target = device(pid)

        async def poll():
            active._confirm(pid)
            await active._sync_account()
            active._notify()
            await hass.async_block_till_done()

        async def call(name="fan_speed", field="speed", value=50, *, printer=target, user=None, response=True):
            return await hass.services.async_call(
                DOMAIN, f"change_print_{name}", {"device_id": printer, field: value},
                blocking=True, return_response=response, context=Context(user_id=user),
            )

        async def rejected(key, *args, **kwargs):
            count = send.await_count
            with pytest.raises(HomeAssistantError) as error:
                await call(*args, **kwargs)
            assert error.value.translation_key == key
            assert send.await_count == count

        integration = await async_get_integration(hass, DOMAIN)
        descriptions = await hass.async_add_executor_job(_load_services_file, integration)
        for lang in ("de", "en"):
            labels = await async_get_translations(hass, lang, "services", [DOMAIN])
            for name, field, _, _ in cases:
                service = f"change_print_{name}"
                desc = descriptions[service]
                assert hass.services.supports_response(DOMAIN, service).value == "optional"
                fields = desc["fields"]
                assert fields["device_id"]["selector"]["device"]["filter"][0]["integration"] == DOMAIN
                assert fields[field]["selector"]["number"]["step"] == 1
                assert labels[f"component.{DOMAIN}.services.{service}.name"]
                assert labels[f"component.{DOMAIN}.services.{service}.fields.{field}.name"]

        for user in (hass_read_only_user.id, "missing"):
            with pytest.raises(Unauthorized):
                await call(user=user)
        await rejected("printer_unavailable", printer="missing")
        await rejected("printer_unavailable", printer=device(other))
        with patch.object(active, "profile", return_value=runtime.Profile()):
            await rejected("setting_unavailable")
        for value in (True, -1, 101, 2.5, "12x"):
            await rejected("setting_range", value=value)
        await rejected("setting_range", "target_nozzle_temperature", "temperature", 261)
        await rejected("setting_range", "target_hotbed_temperature", "temperature", 29)
        await rejected("setting_modes", "speed_mode", "speed_mode", 3)
        assert await call(value="35") == {"status": "already_reported", "speed": 35}
        original = active._sync_account

        async def change_target():
            await original()
            status = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
            registry.async_update_entity(status, new_entity_id="sensor.renamed_printer")

        with patch.object(active, "_sync_account", side_effect=change_target):
            await rejected("setting_changed", user=hass_admin_user.id)
        await hass.async_block_till_done()
        job["id"] = 9
        await rejected("setting_changed")
        send.assert_not_awaited()

        for name, field, value, action in cases:
            result = await call(name, field, value, user=hass_admin_user.id)
            assert result == {"status": "accepted", field: value}
            send.assert_awaited_with(pid, action, value, project="9")
            await rejected("setting_pending")
            job[action] = value
            await poll()
            assert active.hardware_view(pid)["feedback"]["status"] == "confirmed"

        del job["aux_fan_speed_pct"]
        await poll()
        await rejected("setting_unavailable", "aux_fan_speed", "speed", 40)
        job["pause"] = 1
        await poll()
        await rejected("print_required")
        job["pause"] = 0
        await poll()
        async with active._lock:
            await rejected("setting_busy")
        assert await call(value=0, response=False) is None
        sequence = cv.SCRIPT_SCHEMA([{"action": "anyprinthub.change_print_fan_speed",
                                      "data": {"device_id": target, "speed": 50},
                                      "response_variable": "fan_result"}])
        result = await Script(hass, sequence, "Fan", DOMAIN).async_run(context=Context())
        assert result.variables["fan_result"] == {"status": "accepted", "speed": 50}
        job["fan_speed_pct"] = 50
        await poll()
        send.side_effect = CloudError()
        with pytest.raises(HomeAssistantError) as exc:
            await call(value=55)
        assert exc.value.translation_key == "setting_unconfirmed"
        assert send.await_count == 8
        assert await hass.config_entries.async_unload(entry.entry_id)
        await rejected("printer_unavailable")


async def test_hardware_controls_recheck_identity_idle_and_feedback(hass, app, hass_ws_client):
    from custom_components.anyprinthub.light import PrinterLight
    from custom_components.anyprinthub.select import HardwareSelect
    from custom_components.anyprinthub.telemetry import report

    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    row = {"machine_type": 20030, "key": "fixture", "device_status": 1, "is_printing": 1}
    twin = {"model": "Kobra S1", "key": "second", "machine_type": 20028, "device_status": 1,
            "is_printing": 1, "type_function_ids": [40, 41]}
    raw = {"device_status": "online", "device_state": 0, "head_channel_count": 4,
           "hotbed_settings": {"material": 1}, "hardware_settings": {"material": 2, "diameter": "0.4"}}
    job = {"printer_id": pid, "id": 8, "print_status": 1, "pause": 0, "progress": 10,
           "target_nozzle_temp": 210, "target_hotbed_temp": 50, "fan_speed_pct": 35, "print_speed_mode": 1,
           "temp": {"limit": {"nozzle_temp_limit": [170, 260], "hotbed_temp_limit": [30, 95]}},
           "print_speed_model_des": [{"title": "Normal", "print_speed_mode": 1}, {"title": "Fast", "print_speed_mode": 4}]}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: twin}),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "projects", side_effect=lambda *a, **k: {pid: job.copy()}),
        patch.object(Cloud, "hardware", return_value=raw),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "adjust", new_callable=AsyncMock) as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        client = await hass_ws_client(hass)
        active = entry.runtime_data
        registry = er.async_get(hass)
        status = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        entities = [e for e in er.async_entries_for_config_entry(registry, entry.entry_id)
                    if e.domain in ("light", "select")]
        assert len(entities) == 5 and all(e.disabled for e in entities)

        def view():
            return hass.states.get(status).attributes.get("hardware_control", {})

        async def poll():
            active._confirm(pid)
            await active._sync_account()
            active._notify()
            await hass.async_block_till_done()

        seq = 0

        async def request(action, value, success=True, **extra):
            nonlocal seq
            seq += 1
            msg = {"id": seq, "type": "anyprinthub/hardware", "entity_id": status, "action": action,
                   "revision": view()["revision"], "confirmed": True, "value": value, **extra}
            await client.send_json(msg)
            response = await client.receive_json()
            assert response["success"] is success, response
            await hass.async_block_till_done()

        assert set(active.hardware_view(other)["items"]) == {"box_light", "camera_light"}
        assert view()["items"]["camera_light"] == {"type": 3, "current": None}
        assert view()["items"]["nozzle_selection"]["current"] == "steel_04"
        old = view()["revision"]
        await request("camera_light", True, False, confirmed=False)
        await request("camera_light", True, False, entity_id="sensor.other")
        await request("camera_light", 1, False)
        await request("box_light", True, False)
        await request("build_plate_selection", "textured_pei_plate", False)
        await request("nozzle_selection", "steel_02", False)
        await request("fan_speed_pct", 20, False)
        for key, bad in [("device_state", 1), ("device_status", "offline"), ("head_channel_count", True)]:
            previous = raw[key]
            raw[key] = bad
            await request("nozzle_selection", "steel_06", False)
            raw[key] = previous
            await poll()
        send.assert_not_awaited()
        entity = HardwareSelect(entry, pid, "nozzle_selection")
        entity._refresh()
        assert entity.available and entity.current_option == "steel_04"
        await entity.async_select_option("brass_025")
        send.assert_awaited_once_with(pid, "nozzle_selection", "brass_025", count=4)
        assert view()["feedback"]["status"] == "waiting"
        await request("nozzle_selection", "brass_025", False, revision=old)
        await poll()
        assert view()["items"]["nozzle_selection"]["current"] == "steel_04"
        raw["hardware_settings"] = {"material": 1, "diameter": "0.25"}
        await poll()
        assert view()["feedback"]["status"] == "confirmed"
        assert view()["items"]["nozzle_selection"]["current"] == "brass_025"
        await request("build_plate_selection", "smooth_transfer_plate")
        raw["hotbed_settings"] = {"material": 2}
        await poll()
        assert view()["items"]["build_plate_selection"]["current"] == "smooth_transfer_plate"
        active._mqtt_event("ready")
        light = PrinterLight(entry, pid, "camera_light")
        light._refresh()
        assert light.is_on is None
        await light.async_turn_on()
        send.assert_awaited_with(pid, "camera_light", True, light=3)
        active._mqtt_event("report", pid, report({"type": "light", "action": "control",
                            "state": "done", "data": {"type": 3, "status": 1}}, "20030"), "light")
        light._refresh()
        assert light.is_on is True
        row["is_printing"] = 2
        await request("nozzle_selection", "steel_04", False)
        assert view()["items"]["nozzle_selection"]["locked"] == "busy"
        assert view()["items"]["print_speed_mode"]["options"] == {"1": "Normal", "4": "Fast"}
        await request("target_nozzle_temp", 261, False)
        await request("target_hotbed_temp", 0, False)
        await request("print_speed_mode", 3, False)
        await request("aux_fan_speed_pct", 80, False)
        job["id"] = 9
        await request("fan_speed_pct", 60, False)
        await request("fan_speed_pct", 60)
        send.assert_awaited_with(pid, "fan_speed_pct", 60, project="9")
        job["fan_speed_pct"] = 60
        await poll()
        await request("target_nozzle_temp", 215)
        job["target_nozzle_temp"] = 215
        await poll()
        await request("print_speed_mode", 4)
        job.update(print_speed_mode=4, pause=1)
        await poll()
        assert "fan_speed_pct" not in view()["items"]
        assert send.await_count == 6
        row["device_status"] = 2
        await poll()
        assert not view()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_native_file_actions(hass, app, hass_admin_user, hass_read_only_user, tmp_path):
    """Cover all nine actions with HA file ingestion, fake storage and simulated replies."""
    from homeassistant.components.file_upload import FileUploadData
    from homeassistant.core import Context
    from homeassistant.exceptions import Unauthorized
    from homeassistant.helpers.service import _load_services_file
    from homeassistant.loader import async_get_integration
    from custom_components.anyprinthub import file_actions

    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    row = {"machine_type": 20028, "model": "Kobra S1", "key": "fixture",
           "device_status": 1, "is_printing": 1, "type_function_ids": [2, 37, 39]}
    cloud_file = {"id": 13, "old_filename": "Gear.gcode", "machine_type": 20028,
                  "gcode_id": 8, "size": 32768, "thumbnail": "hidden"}
    item = dict(name="Gear.gcode", size=32768, date=100, folder=False, paints=[], reason=None)
    orders = []
    content = b"; printer_model = Anycubic Kobra S1\n; filament_type = PLA\nG1 X12 Y12 E0.5\nG1 X13 E1\nG1 Y10 E2\n"

    async def simulate_upload(transfer, temporary):
        assert b"".join([data async for data in transfer.chunks()]) == content
        return 12

    async def respond(order):
        orders.append(order)
        number = order["order_id"]
        source = "usb" if number in (101, 102) else "local"
        if number in (101, 103):
            path = order["data"]["path"]
            rt._mqtt_event("files", pid, (source, "/other", "ack", []))
            rt._mqtt_event("files", pid, (source, path, "stale", []))
            rt._mqtt_event("files", pid, (source, path, "ack", [item.copy()]))
        if number in (102, 104):
            rt._mqtt_event("deleted", pid, (source, "ack"))
        return "ack"

    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: {"device_status": 2}}),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "projects", return_value={}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "file_page", return_value=[cloud_file]),
        patch.object(Cloud, "space", return_value={"used_bytes": 100, "total_bytes": 200}),
        patch.object(Cloud, "file_order", side_effect=respond) as send,
        patch.object(Cloud, "upload", side_effect=simulate_upload) as upload,
        patch.object(Cloud, "remove_file", new_callable=AsyncMock) as delete,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        rt = entry.runtime_data
        registry = er.async_get(hass)
        status = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        target = registry.async_get(status).device_id
        integration = await async_get_integration(hass, DOMAIN)
        descriptions = await hass.async_add_executor_job(_load_services_file, integration)
        assert len(file_actions.ACTIONS) == 9
        assert file_actions.slot_order("4, 1, 4") == [4, 1, 4]
        assert file_actions.slot_order([4, 1]) == [4, 1]
        assert file_actions.slot_order(4) == [4]
        for invalid_slots in ("4,", "0", "1.5", "1, 1, -3", False):
            with pytest.raises(HomeAssistantError):
                file_actions.slot_order(invalid_slots)
        for name, (action, source) in file_actions.ACTIONS.items():
            assert hass.services.has_service(DOMAIN, name)
            fields = descriptions[name]["fields"]
            assert fields["device_id"]["selector"]["device"]["filter"][0]["integration"] == DOMAIN
            if action != "list":
                assert fields["confirmed"]["default"] is False
            if source == "upload":
                assert ".gcode" in fields["uploaded_gcode_file"]["selector"]["file"]["accept"]

        async def call(name, user=None, response=True, **data):
            return await hass.services.async_call(DOMAIN, name, {"device_id": target, **data},
                                                  blocking=True, return_response=response, context=Context(user_id=user))

        with pytest.raises(Unauthorized):
            await call("request_file_list_local", user=hass_read_only_user.id)
        with pytest.raises(HomeAssistantError):
            await call("request_file_list_local")
        rt.mqtt_status = "ready"
        for name in ("delete_file_local", "print_file_udisk"):
            with pytest.raises(HomeAssistantError):
                await call(name, filename=item["name"])
            with pytest.raises(HomeAssistantError):
                await call(name, filename="../Gear.gcode", confirmed=True)
        for settings in (dict(path="/../folder"), dict(slot_number=[True]), dict(ai_detect=True)):
            with pytest.raises(HomeAssistantError):
                await call("print_file_local", filename=item["name"], confirmed=True, **settings)
        send.assert_not_awaited()

        for suffix, listing, removal in (("local", 103, 104), ("udisk", 101, 102)):
            result = await call("request_file_list_" + suffix, path="/parts", user=hass_admin_user.id)
            assert result["count"] == 1 and result["path"] == "/parts"
            assert result["items"] == [dict(name="Gear.gcode", folder=False, size=32768, date=100)]
            assert (await call("delete_file_" + suffix, path="/parts", filename=item["name"],
                               confirmed=True))["status"] == "deleted"
            assert [o["order_id"] for o in orders[-3:]] == [listing, listing, removal]
            assert (await call("print_file_" + suffix, path="/parts", filename=item["name"],
                               auto_leveling=True, confirmed=True))["status"] == "accepted"
            assert [o["order_id"] for o in orders[-3:]] == [listing, listing, 1]
            assert orders[-1]["data"]["filepath"] == "/parts"
            assert orders[-1]["data"]["task_settings"]["auto_leveling"] == 1
            with pytest.raises(HomeAssistantError):
                await call("print_file_" + suffix, filename=item["name"], confirmed=True)
            rt.files.cooldown.clear()

        async def changed():
            item["size"] += 1

        with patch.object(rt, "_sync_account", side_effect=changed):
            for name in ("print_file_local", "delete_file_udisk"):
                with pytest.raises(HomeAssistantError):
                    await call(name, filename=item["name"], confirmed=True)
                assert orders[-1]["order_id"] in (101, 103)
        for params in ({"file_id": 14, "filename": item["name"]}, {"file_id": 13, "filename": "other.gcode"}):
            with pytest.raises(HomeAssistantError):
                await call("delete_file_cloud", confirmed=True, **params)
        delete.assert_not_awaited()
        assert await call("delete_file_cloud", file_id="13", filename=item["name"], confirmed=True,
                          response=False) is None
        delete.assert_awaited_once_with(13)

        store = FileUploadData(tmp_path, {})
        hass.data["file_upload"] = store

        def stage(index, body):
            uid = f"{index:032x}"
            store.files[uid] = "Example.gcode"
            store.file_dir(uid).mkdir()
            store.file_path(uid).write_bytes(body)
            return uid

        invalid = await hass.async_add_executor_job(stage, 1, b"not gcode")
        with pytest.raises(HomeAssistantError):
            await call(file_actions.SAVE, uploaded_gcode_file=invalid, confirmed=True)
        wrong = await hass.async_add_executor_job(stage, 4, content.replace(b"Kobra S1", b"Kobra X"))
        with pytest.raises(HomeAssistantError):
            await call(file_actions.SAVE, uploaded_gcode_file=wrong, confirmed=True)
        upload.assert_not_awaited()
        indexed = dict(cloud_file, id=12, old_filename="Example.gcode", size=len(content))
        Cloud.file_page.return_value = [cloud_file, indexed]
        project = dict(file_id=12, gcode_id=8, paint_infos=[dict(paint_index=0, material_type="PLA")])
        events = []
        hass.bus.async_listen("anyprinthub_event", lambda event: events.append(event.data))
        for i, name in enumerate((file_actions.SAVE, "print_and_upload_no_cloud_save"), 2):
            uid = await hass.async_add_executor_job(stage, i, content)
            with patch.object(Cloud, "_request", return_value=project) as metadata:
                result = await call(name, uploaded_gcode_file=uid, confirmed=True)
                assert metadata.await_count == int(i == 2)
            await hass.async_block_till_done()
            assert events[-1] == {"type": "print_cloud_start", "source": "upload", "entity_id": status}
            assert result["saved_in_cloud"] is (i == 2)
            assert upload.await_args.args[1] is (i == 3)
            assert orders[-1]["data"]["file_id"] == 12 and orders[-1]["data"]["is_delete_file"] == i - 2
            rt.files.cooldown.clear()
            with pytest.raises(HomeAssistantError):
                await call(name, uploaded_gcode_file=uid, confirmed=True)
        assert not store.files and upload.await_count == 2
        assert not rt.files.browsers and not rt.files.active_actions and not hass.data[DOMAIN]["transfers"]
        assert item["name"] not in str(hass.states.get(status).attributes)
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_file_browser_explicit_orders_and_single_use_review(hass, app, hass_ws_client):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    row = {"machine_type": 20028, "model": "Kobra S1", "key": "fixture",
           "device_status": 1, "is_printing": 1, "type_function_ids": [2, 37, 39]}
    file = {"id": 13, "old_filename": "Gear.gcode", "machine_type": 20028, "gcode_id": 8,
            "thumbnail": "private", "size": 32768, "ignored": "private"}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: dict(row, key="second")}),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "projects", return_value={}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "file_page", return_value=[file]),
        patch.object(Cloud, "space", return_value={"used_bytes": 100, "total_bytes": 200}),
        patch.object(Cloud, "file_colors", return_value=[]),
        patch.object(Cloud, "file_order", return_value="ack") as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        client = await hass_ws_client(hass)
        rt = entry.runtime_data
        status = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        seq = 0

        async def request(action, success=True, **extra):
            nonlocal seq
            seq += 1
            await client.send_json(dict(id=seq, type="anyprinthub/files", entity_id=status, action=action, **extra))
            response = await client.receive_json()
            assert response["success"] is success, response
            return response.get("result")

        listing = await request("cloud")
        assert "private" not in str(listing) and listing["space"]["used_bytes"] == 100
        key = listing["items"][0]["key"]
        await request("detail", False, key="invalid")
        view = await request("detail", key=key)
        assert view["file_id"] == 13
        assert not view["reason"] and "auto_leveling" in view["options"]
        await request("review", False, key=key, slots=[], options={"ai_detect": True})

        async def review():
            result = await request("review", key=key, slots=[], options={"auto_leveling": True})
            return result["ticket"]

        alerts = []
        hass.bus.async_listen("anyprinthub_material_shortage", lambda e: alerts.append(e.data))
        quote = {"shortage": True, "rows": [{"slot": 1, "after": -12.5, "replacement": {"name": "hidden"}}]}
        with patch.object(entry.runtime_data.rolls, "estimate", return_value=(quote, "stock")):
            assert await review() is None
            await hass.async_block_till_done()
        assert alerts == [{"entity_id": status, "slots": [{"slot": 1, "missing_g": 12.5}]}]
        ticket = await review()
        await request("start", False, key=ticket)
        file["size"] += 1
        await request("start", False, key=ticket, confirmed=True)
        file["size"] -= 1
        await request("directory", False, source="usb", confirmed=False)
        await request("directory", False, source="usb", confirmed=True)
        send.assert_not_awaited()
        ticket = await review()
        await request("start", key=ticket, confirmed=True)
        await request("start", False, key=ticket, confirmed=True)
        send.assert_awaited_once()
        order = send.await_args.args[0]
        assert order["data"]["file_id"] == 13 and order["data"]["task_settings"]["auto_leveling"] == 1
        assert order["ams_info"] is None

        async def listing_reply(order):
            assert order["order_id"] == 101
            path = order["data"]["path"]
            for source, msgid in (("local", "ack"), ("usb", "wrong"), ("usb", "ack")):
                rt._mqtt_event("files", pid, (source, path, msgid, [
                    {"name": "models", "folder": True}] if path == "/" else []))
            return "ack"

        rt.mqtt_status = "ready"
        send.side_effect = listing_reply
        result = await request("directory", source="usb", confirmed=True)
        result = await request("directory", source="usb", key=result["items"][0]["key"], confirmed=True)
        assert result["path"] == "/models" and result["items"] == []
        assert rt.files.counts[pid, "usb"]["folders"] == 1
        compat_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_v1_file_list_udisk")
        assert hass.states.get(compat_id).state == "loaded"
        assert hass.states.get(compat_id).attributes["file_info"] is None
        assert rt.export_status(pid)["directories"]["usb"] == "matched"
        assert "models" not in str(rt.export_status(pid))
        assert rt.start_recording(pid) == {"duration_s": 900}
        assert rt.export_status(pid)["recording"]["active"]
        assert "Gear.gcode" not in str(hass.states.get(status).attributes)
        rt.files.cooldown.clear()
        record = {"name":"demo.gcode","folder":False,"size":123,"date":100}
        calls = []

        async def remove_reply(order):
            calls.append(order["order_id"])
            if order["order_id"] == 101:
                rt._mqtt_event("files", pid, ("usb", "/", "ack", [record.copy()]))
            else:
                rt._mqtt_event("deleted", pid, ("usb", "stale"))
                rt._mqtt_event("deleted", pid, ("usb", "ack"))
            return "ack"

        from dataclasses import replace
        profile = rt.profiles[pid]
        rt.profiles[pid] = replace(profile, model=replace(profile.model, number="20030"))

        async def alternative_id(order):
            rt._mqtt_event("files", pid, ("usb", "/", "printer-id", [record.copy()]))
            return "cloud-id"

        send.side_effect = alternative_id
        result = await request("directory", source="usb", confirmed=True)
        assert result["read_only"] and rt.files.directory_state[pid, "usb"] == "read_only"
        for action in ("delete_review", "detail", "preview"):
            await request(action, False, key=result["items"][0]["key"])
        assert result["can_verify"]
        await request("verify", False, confirmed=True)  # same response ID is not independent
        async def new_id(order):
            rt._mqtt_event("files", pid, ("usb", "/", "fresh-id", [record.copy()]))
            return "cloud-id"

        send.side_effect = new_id
        checked = await request("verify", confirmed=True)
        assert not checked["read_only"] and not checked["items"][0]["locked"]
        pending_ids = iter(["root-a", "root-b"])
        async def root_reply(order):
            rt._mqtt_event("files", pid, ("usb", None, next(pending_ids), [record.copy()]))
            return "cloud-id"

        send.side_effect = root_reply
        result = await request("directory", source="usb", confirmed=True)
        assert result["reason"] == "no_path" and result["can_verify"] and result["read_only"]
        assert not (await request("verify", confirmed=True))["read_only"]
        rt.profiles[pid] = profile
        send.side_effect = remove_reply
        result = await request("directory", source="usb", confirmed=True)
        remote = result["items"][0]["key"]
        with patch.object(rt, "_sync_account", new_callable=AsyncMock):
            ticket = (await request("delete_review", key=remote))["ticket"]
            record["size"] += 1
            await request("delete", False, key=ticket, confirmed=True)
            assert calls == [101,101]
            record["size"] -= 1
            ticket = (await request("delete_review", key=remote))["ticket"]
            await request("delete", key=ticket, confirmed=True)
            assert calls == [101,101,101,102]
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_local_spools_revision_restart_account_and_auto_usage(hass, app, hass_ws_client):
    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    first = {"id": 0, "loaded_slot": 0, "slots": [
        {"index": i, "status": 5, "color": [16, 54, 29], "type": "PLA", "sku": "same"}
        for i in range(2)]}
    row = {"machine_type": 20030, "key": "fixture", "device_status": 1, "is_printing": 1,
           "multi_color_box": [first]}
    job = {"printer_id": pid, "id": 15, "print_status": 1, "gcode_id": 23, "progress": 10,
           "slice_param": {"paint_infos": [{"paint_index": 0, "material_type": "PLA", "filament_used": 20}]}}
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: {"device_status": 2}}),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "projects", side_effect=lambda *a, **k: {pid: job.copy()}),
        patch.object(Cloud, "hardware", return_value={}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "file_order", new_callable=AsyncMock) as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        client = await hass_ws_client(hass)
        status = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        seq = 0

        async def request(action="list", success=True, **extra):
            nonlocal seq
            seq += 1
            await client.send_json(dict(id=seq, type="anyprinthub/spools", entity_id=status, action=action, **extra))
            response = await client.receive_json()
            assert response["success"] is success, response
            return response.get("result")

        data = await request()
        assert len(data["slots"]) == 2 and not data["rolls"]
        payload = dict(slot=4, name="Test spool", capacity=1000, remaining=120, threshold=100, price=25,
                       manufacturer="Test brand", product="Demo+", code="Test-01", material="PLA",
                       color=[16,54,29], diameter=1.75, tare=150,
                       revision=data["revision"])
        await request("create", False, **payload)
        result = await request("create", confirmed=True, **payload)
        await request("create", False, confirmed=True, **payload)
        rid = result["rolls"][0]["id"]
        assert result["rolls"][0]["used"] == 0  # Starting with a partial spool is not consumption.
        assert result["slots"][0]["roll"] == rid and not result["slots"][1]["roll"]
        assert "Test spool" not in str(hass.states.get(status).attributes)
        assert "Test brand" not in str(hass.states.get(status).attributes)
        assert "tag" not in result["rolls"][0] and not result["slots"][0]["ambiguous"]
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        restored = (await request())["rolls"][0]
        assert restored["remaining"] == 120
        for key in ("manufacturer", "product", "material", "color", "code", "diameter", "tare"):
            assert restored[key] == payload[key]
        active = entry.runtime_data

        async def sync():
            active._confirm(pid)
            await active._sync_account()
            active._notify()
            await hass.async_block_till_done()

        row["is_printing"] = 2
        await sync()
        assert (await request())["rolls"][0]["locked"]
        row["is_printing"], job["print_status"], job["progress"] = 1, 2, 100
        await sync()
        await sync()
        data = await request()
        assert data["rolls"][0]["remaining"] == 100
        assert data["stats"]["day"]["cost"] == 0.5
        assert data["stats"]["month"]["grams"] == 20
        assert active.rolls.level(pid, 4)["low"]
        low = er.async_get(hass).async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_{pid}_filament_low")
        assert hass.states.get(low).state == "on"
        colors = {"paints": [{"grams": 10}, {"grams": 15}], "grams": 25}
        cost, _ = active.rolls.estimate(pid, colors, [4, 4])
        assert cost["cost"] == 0.625 and not cost["shortage"]
        assert cost["rows"] == [dict(slot=4, material="PLA", color=[16,54,29], grams=25,
                                     remaining=100, after=75, low=True, cost=0.625)]
        over, _ = active.rolls.estimate(pid, {"paints": [{"grams": 110}]}, [4])
        assert over["shortage"] and over["rows"][0]["after"] == -10
        missing, _ = active.rolls.estimate(pid, colors, [4,5])
        assert missing["cost"] is None and missing["rows"][1]["remaining"] is None
        data = await request("assign", roll=rid, slot=5, confirmed=True, revision=data["revision"])
        assert data["slots"][1]["roll"] == rid and not data["slots"][0]["roll"]
        data = await request("consume", roll=rid, grams=5, confirmed=True, revision=data["revision"])
        assert data["rolls"][0]["remaining"] == 95 and data["stats"]["all"]["grams"] == 25
        assert data["rolls"][0]["used"] == 25 and data["rolls"][0]["used_estimated"]
        await request("create", False, **{**payload, "revision": data["revision"], "confirmed": True})
        data = await request("create", **{**payload, "code":"", "revision": data["revision"], "confirmed": True})
        quote, _ = active.rolls.estimate(pid, {"paints": [{"grams": 110}]}, [5])
        assert quote["rows"][0]["replacement"]["slot"] == 4
        data = await request("detach", roll=rid, revision=data["revision"], confirmed=True)
        assert hass.states.get(low).state == "off"
        send.assert_not_awaited()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_upload_and_delete_are_explicit_and_scoped(hass, app, hass_ws_client, hass_client):
    from io import BytesIO
    from base64 import b64encode
    from PIL import Image

    entry = fixture_entry(hass)
    pid, other = entry.data["printers"]
    row = {"machine_type": 20028, "model": "Kobra S1", "key": "fixture",
           "device_status": 1, "is_printing": 1, "type_function_ids": [2, 37]}
    file = {"id": 13, "old_filename": "Gear.gcode", "machine_type": 20028, "gcode_id": 8, "size": 32768}
    pic = BytesIO()
    Image.new("RGB", (4, 4), "red").save(pic, "PNG")
    content = (b";TIME:123\n; printer_model = Anycubic Kobra S1\n; filament used [g] = 18.5\n"
               b"; filament_type = PLA\n; thumbnail begin 4x4 100\n; "+b64encode(pic.getvalue())+
               b"\n; thumbnail end\nG1 X12 Y12 E0.5\nG1 X13 E1\nG1 Y10 E2\n")

    async def simulate_upload(transfer, temporary):
        assert b"".join([data async for data in transfer.chunks()]) == content
        return 12

    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row, other: dict(row, key="second")}),
        patch.object(Cloud, "info", return_value={}),
        patch.object(Cloud, "projects", return_value={}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "file_page", return_value=[file]),
        patch.object(Cloud, "space", return_value={"used_bytes": 100, "total_bytes": 200}),
        patch.object(Cloud, "upload", side_effect=simulate_upload) as upload,
        patch.object(Cloud, "remove_file", new_callable=AsyncMock) as delete,
        patch.object(Cloud, "file_order", return_value="ack") as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        client = await hass_ws_client(hass)
        http = await hass_client()
        rt = entry.runtime_data
        status = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        seq = 0

        async def request(action, success=True, **extra):
            nonlocal seq
            seq += 1
            await client.send_json(dict(id=seq, type="anyprinthub/files", entity_id=status, action=action, **extra))
            response = await client.receive_json()
            assert response["success"] is success, response
            return response.get("result")

        async def stage():
            result = await request("begin", name="Example.gcode", size=len(content))
            key = result["key"]
            headers = {"X-Offset": "0", "X-Transfer": key}
            url = "/api/anyprinthub/transfer"
            assert (await http.post(url, data=content[:10], headers=headers)).status == 200
            assert (await http.post(url, data=content, headers=headers)).status == 400
            headers["X-Offset"] = "10"
            assert (await http.post(url, data=content[10:], headers=headers)).status == 200
            value = await request("inspect", key=key)
            assert value["grams"] == 18.5 and value["seconds"] == 123 and "_image" not in value
            assert (await request("preview", key=key))["image"].startswith("iVBOR")
            return key

        await request("begin", False, name="../Test.gcode", size=1)
        key = await stage()
        await request("save", False, key=key, confirmed=False)
        await request("abort", key=key)
        assert not rt.files.transfer.fp
        await request("save", False, key=key, confirmed=True)
        upload.assert_not_awaited()
        key = await stage()
        await request("save", key=key, confirmed=True)
        await request("save", False, key=key, confirmed=True)
        assert upload.await_count == 1 and not upload.await_args.args[1]
        listing = await request("cloud")
        remote = listing["items"][0]["key"]
        ticket = (await request("delete_review", key=remote))["ticket"]
        await request("delete", False, key=ticket, confirmed=False)
        file["size"] += 1
        await request("delete", False, key=ticket, confirmed=True)
        delete.assert_not_awaited()
        file["size"] -= 1
        ticket = (await request("delete_review", key=remote))["ticket"]
        await request("delete", key=ticket, confirmed=True)
        await request("delete", False, key=ticket, confirmed=True)
        delete.assert_awaited_once_with(13)
        key = await stage()
        await request("detail", key=key)
        ticket = (await request("review", key=key, slots=[], options={}))["ticket"]
        await request("start", False, key=ticket, confirmed=False)
        send.assert_not_awaited()
        assert upload.await_count == 1
        await request("start", key=ticket, confirmed=True)
        send.assert_awaited_once()
        data = send.await_args.args[0]["data"]
        assert data["filetype"] == 0 and data["is_delete_file"] == 1 and data["file_id"] == 12
        assert upload.await_count == 2 and upload.await_args.args[1]
        row["is_printing"] = 2
        job = {"id": 123, "printer_id": pid, "gcode_name": "Example.gcode", "file_id": 12,
               "print_status": 1, "progress": 10}
        with patch.object(Cloud, "projects", return_value={pid: job}):
            await rt._sync_account()
            view = rt.files.job_preview(pid)
            scene = await request("object", key=view["key"])
            geometry = scene["paths"]
            assert scene["animation"]["layers"] >= 1
            assert scene["animation"]["tags"] not in str(rt.snapshot(pid))
            assert geometry and geometry not in str(rt.snapshot(pid))
            assert not rt.files.job_preview(other)
            job["id"] = 456
            await rt._sync_account()
            await request("object", False, key=view["key"])
            second = rt.files.job_preview(pid)
            assert second["data"] == geometry  # saved file, same printer, ID and name
            job.update(id=457, file_id=14)
            await rt._sync_account()
            second = rt.files.job_preview(pid)
            assert not second["data"]
            key = await stage()
            await request("inspect", False, key=key, preview_job=second["key"])
            assert not rt.files.transfer.fp
            result = await request("begin", name="Example.gcode", size=len(content))
            headers = {"X-Offset": "0", "X-Transfer": result["key"]}
            assert (await http.post("/api/anyprinthub/transfer", data=content, headers=headers)).status == 200
            assert (await request("inspect", key=result["key"], preview_job=second["key"]))["paths"] == geometry
            assert not rt.files.transfer.fp
            import io
            import zipfile
            job.update(id=458, file_id=15, gcode_name="Example.gcode.3mf")
            await rt._sync_account()
            third = rt.files.job_preview(pid)
            for count in (1, 2):
                packet = io.BytesIO()
                with zipfile.ZipFile(packet, "w", zipfile.ZIP_DEFLATED) as archive:
                    for index in range(count):
                        archive.writestr(f"Metadata/plate_{index+1}.gcode", content)
                data = packet.getvalue()
                result = await request("begin", name=job["gcode_name"], size=len(data))
                headers = {"X-Offset": "0", "X-Transfer": result["key"]}
                assert (await http.post("/api/anyprinthub/transfer", data=data, headers=headers)).status == 200
                response = await request("inspect", count == 1, key=result["key"], preview_job=third["key"])
                if count == 1:
                    assert response["paths"] == geometry
            result = await request("begin", name="Test.3mf", size=len(data))
            headers = {"X-Offset": "0", "X-Transfer": result["key"]}
            assert (await http.post("/api/anyprinthub/transfer", data=data, headers=headers)).status == 200
            choice = await request("inspect", key=result["key"])
            assert choice["preview_only"] and len(choice["plates"]) == 2
            plate = await request("inspect", key=result["key"], plate=2)
            assert plate["paths"] == geometry and rt.files.transfer.phase == "preview"
            await request("save", False, key=result["key"], confirmed=True)
            await request("abort", key=result["key"])
            row["is_printing"] = 1
            await rt._sync_account()
            assert not rt.files.job_preview(pid)
            assert send.await_count == 1 and upload.await_count == 2
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_abort_during_transfer_releases_reservation_and_closes_file(hass, app):
    from custom_components.anyprinthub.transfer import Transfer
    from custom_components.anyprinthub.cloud import LOCK, UNLOCK
    from types import SimpleNamespace

    entered = asyncio.Event()
    calls = []

    async def transport(path, *, payload):
        calls.append((path, payload))
        if path == LOCK:
            return {"id": 5, "preSignUrl": "test"}
        assert path == UNLOCK
        return ""

    async def waiting(*args):
        entered.set()
        await asyncio.Event().wait()

    hass.data.setdefault(DOMAIN, {})
    rt = SimpleNamespace(hass=hass, api=Cloud(None, app), _closed=False)
    tx = Transfer(rt, (("demo",1),"1"), lambda: True, "test.gcode", 10)
    await tx.append(0, b"G1 X3 E2  ")
    await tx.inspect(SimpleNamespace(label="Kobra X", technology="fdm"))
    with patch.object(Cloud, "_request", side_effect=transport), patch.object(Cloud, "_put_file", side_effect=waiting):
        task = asyncio.create_task(tx.send(True))
        await asyncio.wait_for(entered.wait(), 3)
        await tx.close()
        with pytest.raises(ValueError):
            await task
    assert calls[-1] == (UNLOCK, {"id":5, "is_delete_cos":1})
    assert tx.fp is None and tx.key not in tx.registry


async def test_resin_settings_and_compatibility_preview(hass, app, hass_admin_user, hass_read_only_user):
    from homeassistant.core import Context
    from homeassistant.exceptions import Unauthorized
    from custom_components.anyprinthub import hardware
    entry = fixture_entry(hass)
    pid = entry.data["printers"][0]
    row = dict(model="Anycubic M7 Pro", device_status=1, is_printing=2, key="fixture",
               machine_type=98765, type_function_ids=[3, 35])
    job = dict(id=45, printer_id=pid, print_status=1, pause=0, on_time=2.5,
               off_time=0, bottom_layers=5, bottom_time=22)
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: row}),
        patch.object(Cloud, "info", return_value={"base": {"material_type": "Resin"}}),
        patch.object(Cloud, "projects", return_value={pid: job}),
        patch.object(Cloud, "project_page", return_value=[]),
        patch.object(Cloud, "adjust", new_callable=AsyncMock) as send,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        reg = er.async_get(hass)
        eid = reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{pid}_printer_status")
        device = reg.async_get(eid).device_id
        async def call(name, user=hass_admin_user, **args):
            return await hass.services.async_call(
                DOMAIN, name, dict(device_id=device, **args), blocking=True,
                return_response=True, context=Context(user_id=user.id))
        plan = await call("migrate_entity_ids", prefix="tester")
        pair = next(x for x in plan["entities"] if x["target"] == "sensor.tester_job_on_time")
        assert plan["dry_run"] and pair["state"] == "available" and not reg.async_get(pair["target"])
        args = dict(prefix="tester", dry_run=False, source=pair["source"], target=pair["target"])
        with pytest.raises(HomeAssistantError):
            await call("migrate_entity_ids", **args)
        hass.states.async_set(pair["target"], "occupied")
        with pytest.raises(HomeAssistantError):
            await call("migrate_entity_ids", **args, confirmed=True)
        hass.states.async_remove(pair["target"])
        await call("migrate_entity_ids", **args, confirmed=True)
        await hass.async_block_till_done()
        assert reg.async_get(pair["target"]) and not reg.async_get(pair["source"])
        current = await call("migrate_entity_ids", prefix="tester")
        undo = next(x for x in current["entities"] if x["source"] == pair["target"])
        assert undo["can_restore"] and undo["original"] == pair["source"]
        revert = dict(prefix="tester", dry_run=False, undo=True, confirmed=True, source=pair["target"])
        with pytest.raises(HomeAssistantError):
            await call("migrate_entity_ids", **revert, target="sensor.unrelated")
        hass.states.async_set(pair["source"], "occupied")
        with pytest.raises(HomeAssistantError):
            await call("migrate_entity_ids", **revert, target=pair["source"])
        hass.states.async_remove(pair["source"])
        await call("migrate_entity_ids", **revert, target=pair["source"])
        await hass.async_block_till_done()
        assert reg.async_get(pair["source"]) and not reg.async_get(pair["target"])
        with pytest.raises(Unauthorized):
            await call("change_print_on_time", hass_read_only_user, current=2.5, time=2.75, confirmed=True)
        for val in (0, 61, True, 1.2345, "nan"):
            with pytest.raises(HomeAssistantError):
                await call("change_print_on_time", current=2.5, time=val, confirmed=True)
        with pytest.raises(HomeAssistantError):
            await call("change_print_on_time", current=3, time=2.75, confirmed=True)
        with pytest.raises(HomeAssistantError):
            await call("change_print_bottom_layers", current=5, layers=3.5, confirmed=True)
        send.assert_not_awaited()
        for key, value in (("on_time", 2.75), ("off_time", 1.1), ("bottom_layers", 4), ("bottom_time", 21)):
            field = "layers" if key == "bottom_layers" else "time"
            assert hardware.order(pid, key, value, project="45") == {
                "printer_id": int(pid), "project_id": 45, "order_id": 6, "data": {"settings": {key: value}}}
            result = await call("change_print_" + key, current=job[key], confirmed=True, **{field: value})
            assert result["status"] == "accepted"
            send.assert_awaited_with(pid, key, value, project="45")
            job[key] = value
            rt = entry.runtime_data
            rt._last_poll = None
            await rt._tick(None)
        assert send.await_count == 4
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_rejected_status_query_recovers_without_replaying_order(hass, app):
    entry = fixture_entry(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "renewal_access": "synthetic-access"})
    pid = entry.data["printers"][0]
    async def exchange(client, access):
        client.token = "new-fixture"
    with (
        patch.object(Cloud, "identify", new_callable=AsyncMock),
        patch.object(Cloud, "printers", return_value={pid: {"machine_type": 20030, "device_status": 2}}),
        patch.object(Cloud, "login", autospec=True, side_effect=exchange) as login,
        patch.object(Cloud, "adjust") as send,
        patch.object(type(entry), "async_start_reauth") as reauth,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        rt = entry.runtime_data
        async with rt._lock:
            await rt._request_failure(CloudError("invalid_auth"))
        assert entry.data["token"] == "new-fixture"
        assert rt.connection_details(pid)["last_session_renewal"]
        assert rt.cloud_status == "connected"
        assert not reauth.called
        async with rt._lock:
            await rt._request_failure(CloudError("invalid_auth"))
        assert login.await_count == 1
        reauth.assert_called_once()
        send.assert_not_awaited()
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_account_health_intervals(hass):
    from types import SimpleNamespace
    from custom_components.anyprinthub.maintenance import Health
    from custom_components.anyprinthub import archive

    async def db(func, *args):
        return await hass.async_add_executor_job(func, archive.database_path(hass), *args)
    rt = SimpleNamespace(hass=hass, history=SimpleNamespace(_db=db), cloud_status="connected",
                         entry=SimpleNamespace(data={"account":"fixture"}), mqtt_status="ready")
    health = Health(rt)
    for state in ("ready", "disconnected", "ready", "idle", "ready"):
        rt.mqtt_status = state
        health.observe()
        start, *rest = health.last
        health.last = start - 60, *rest
    await health.flush()
    summary = await Health(rt).summary()
    assert summary["1"]["seconds"] >= 300 and summary["30"]["cloud"] == 100
    assert summary["7"]["drops"] == summary["7"]["reconnects"] == 1
    assert summary["1"]["mqtt"] == pytest.approx(75, abs=0.1)
    rt.entry.data["account"] = "another"
    assert (await Health(rt).summary())["7"]["mqtt"] is None
