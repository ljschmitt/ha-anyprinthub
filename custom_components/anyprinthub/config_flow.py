"""Account sign-in, explicit printer selection and optional verified MQTT."""

from __future__ import annotations

import asyncio
import socket
import ssl
import time
from functools import partial
from threading import Event

import voluptuous as vol
from aiohttp import DummyCookieJar
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import http, selector
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from . import DOMAIN, cooldowns, storage
from .ca_store import CONSENT_VERSION, ensure_cache, tls_rejected, verify_cached_broker
from .cloud import Application, Cloud, CloudError, valid_token
from .password_login import PasswordLoginError, async_password_login
from .workbench import QUERIES


def secure_request():
    request = http.current_request.get()
    if request is None:
        return False
    if request.scheme == "https":
        return True
    try:
        from hass_nabucasa import remote
    except ImportError:
        return False
    return remote.is_cloud_request.get() is True


def masked():
    return selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))


async def authorize(hass, application, credentials, expected=None):
    """Keep the access token for session renewal only after explicit consent."""
    session = async_create_clientsession(
        hass, verify_ssl=True, auto_cleanup=False, cookie_jar=DummyCookieJar()
    )
    try:
        access = credentials.get("access_token", "").strip()
        email = credentials.get("email", "").strip()
        password = credentials.get("password", "")
        profile = credentials.get("profile", "slicer")
        device_id = credentials.get("device_id", "").strip()
        if profile not in {"slicer", "web", "android"}:
            raise CloudError("invalid_auth")
        if profile != "slicer" and (not access or credentials.get("remember_access")):
            raise CloudError("session_only")
        if profile == "android" and (not valid_token(device_id) or len(device_id) > 128):
            raise CloudError("device_id_required")
        if profile != "android" and device_id:
            raise CloudError("choose_one")
        if access and (email or password):
            raise CloudError("choose_one")
        if not access:
            if not application.client_id:
                raise CloudError("password_login_unsupported")
            if not email or not password:
                raise CloudError("invalid_auth")
            access = await async_password_login(session, application.client_id, email, password)
        api = Cloud(session, application, profile=profile, device_id=device_id or None)
        phase = "exchange_failed"
        try:
            if profile == "slicer":
                await api.login(access)
            else:
                api.token = access
            phase = "profile_failed"
            await api.identify(expected)
            phase = "printers_failed"
            rows = await api.printers()
        except CloudError as error:
            if error.reason == "cannot_connect":
                raise CloudError(phase, error.status, error.code) from None
            raise
        if not rows:
            raise CloudError("no_printers")
        data = {"account": api.account, "token": api.token}
        if profile != "slicer":
            data["profile"] = profile
        if profile == "android":
            data["device_id"] = device_id
        if credentials.get("remember_access") is True:
            data["renewal_access"] = access
        return data, rows
    finally:
        session.detach()


def _prepare_mqtt(directory, *, from_package, enable_mqtt, cancel, progress=None):
    """Keep package failures distinct from broker alerts. Runs in the executor."""
    if from_package is not True and enable_mqtt is not True:
        return None
    checking_broker = not from_package
    try:
        result = ensure_cache(
            directory, consent=True, from_package=from_package, cancel=cancel,
            progress=(lambda value: progress(value * 0.9)) if progress else None,
        )
        # Direct retrieval already completed a second authenticated handshake.
        if enable_mqtt is True and result["source"] != "mqtt_broker":
            checking_broker = True
            verify_cached_broker(directory, cancel)
    except Exception as error:
        if not checking_broker:
            return "package_failed"
        if isinstance(error, ssl.SSLCertVerificationError):
            return "ca_failed"
        if isinstance(error, ssl.SSLError):
            return "tls_rejected" if tls_rejected(error) else "tls_failed"
        if isinstance(error, (TimeoutError, ConnectionError, socket.gaierror)):
            return "mqtt_unreachable"
        if isinstance(error, (OSError, ValueError, RuntimeError)):
            return "ca_failed"
        raise
    if progress:
        progress(1.0)
    return None


class CertificateStep:
    """Keep package download permission separate from the MQTT preference."""

    _ca_task: asyncio.Task[str | None] | None = None
    _ca_cancel: Event | None = None
    _ca_enable_mqtt = False
    _mode = "always"
    _file_names = False
    _query_lights = False
    _saved = None
    _material_profiles = False
    _preferences = False
    _queries = ()

    async def async_step_mqtt(self, user_input=None):
        errors = {}
        if user_input is not None:
            self._mode = user_input.get("mqtt_mode", "always")
            self._file_names = user_input.get("file_names") is True
            if self._mode == "never":
                user_input = {**user_input, "consent": False, "query_lights": False,
                              "allow_material_profiles": False, "allow_preferences": False,
                              **{"query_" + key: False for key in QUERIES}}
            self._query_lights = user_input.get("query_lights") is True
            self._material_profiles = user_input.get("allow_material_profiles") is True
            self._preferences = user_input.get("allow_preferences") is True
            self._queries = tuple(k for k in QUERIES if user_input.get("query_" + k) is True)
            if (self._mode in ("print", "drying", "online") or self._query_lights or self._queries or self._preferences
                    or self._material_profiles) and user_input.get("consent") is not True:
                return self._mqtt_form({"base": "mqtt_consent_required"})
            if user_input.get("download_package") is True:
                self._ca_enable_mqtt = user_input.get("consent") is True
                self._ca_cancel = Event()
                self._ca_task = self.hass.async_create_task(self._download_package(self._ca_cancel))
                # Even a fast cache hit must register the HA completion callback.
                return self._package_progress()
            if user_input.get("consent") is not True:
                return self._finish(0)
            cancel = Event()
            try:
                error = await self.hass.async_add_executor_job(partial(
                    _prepare_mqtt, storage(self.hass), from_package=False, enable_mqtt=True, cancel=cancel,
                ))
            except asyncio.CancelledError:
                cancel.set()
                raise
            if not error:
                return self._finish(CONSENT_VERSION)
            errors["base"] = error
        return self._mqtt_form(errors)

    def _mqtt_options(self, consent, previous=None):
        options = dict(previous or {})
        options["mqtt_consent"] = consent
        if consent and self._material_profiles:
            options["allow_material_profiles"] = True
        else:
            options.pop("allow_material_profiles", None)
        if consent and self._preferences:
            options["allow_preferences"] = True
        else:
            options.pop("allow_preferences", None)
        options.pop("print_only", None)
        options.pop("mqtt_mode", None)
        options.pop("file_names", None)
        if self._mode == "never" or (consent and self._mode != "always"):
            options["mqtt_mode"] = self._mode
        if self._file_names:
            options["file_names"] = True
        if consent and self._query_lights:
            options["query_lights"] = True
        else:
            options.pop("query_lights", None)
        for key in QUERIES:
            if consent and key in self._queries:
                options["query_" + key] = True
            else:
                options.pop("query_" + key, None)
        return options

    def _mqtt_form(self, errors):
        saved = self._saved or {}
        return self.async_show_form(
            step_id="mqtt",
            data_schema=vol.Schema({
                vol.Required("download_package", default=False): bool,
                vol.Required("consent", default=saved.get("mqtt_consent") == CONSENT_VERSION): bool,
                vol.Required("mqtt_mode", default=saved.get("mqtt_mode", "print" if saved.get("print_only")
                                                            else "always")): selector.SelectSelector(
                    selector.SelectSelectorConfig(options=["always", "print", "drying", "online", "never"],
                                                  translation_key="mqtt_mode", mode=selector.SelectSelectorMode.DROPDOWN)),
                vol.Required("file_names", default=saved.get("file_names") is True): bool,
                vol.Required("query_lights", default=saved.get("query_lights") is True): bool,
                **{vol.Required("query_" + k, default=saved.get("query_" + k) is True): bool for k in QUERIES},
                vol.Required("allow_material_profiles", default=saved.get("allow_material_profiles") is True): bool,
                vol.Required("allow_preferences", default=saved.get("allow_preferences") is True): bool,
            }),
            errors=errors,
        )

    async def _download_package(self, cancel):
        loop = asyncio.get_running_loop()

        def progress(value):
            if not cancel.is_set():
                loop.call_soon_threadsafe(self.async_update_progress, value)

        try:
            return await self.hass.async_add_executor_job(partial(
                _prepare_mqtt, storage(self.hass), from_package=True, enable_mqtt=self._ca_enable_mqtt,
                cancel=cancel, progress=progress,
            ))
        except asyncio.CancelledError:
            cancel.set()
            raise

    def _package_progress(self):
        return self.async_show_progress(
            step_id="mqtt_ca_download", progress_action="mqtt_ca_download",
            progress_task=self._ca_task,
        )

    async def async_step_mqtt_ca_download(self, user_input=None):
        if self._ca_task is None:
            return self._mqtt_form({})
        if not self._ca_task.done():
            return self._package_progress()
        return self.async_show_progress_done(next_step_id="mqtt_ca_complete")

    async def async_step_mqtt_ca_complete(self, user_input=None):
        task = self._ca_task
        if task is None or not task.done():
            return await self.async_step_mqtt_ca_download()
        self._ca_task = None
        error = "package_failed" if task.cancelled() else task.result()
        if error:
            return self._mqtt_form({"base": error})
        return self._finish(CONSENT_VERSION if self._ca_enable_mqtt else 0)

    @callback
    def async_remove(self):
        if self._ca_cancel is not None:
            self._ca_cancel.set()
        super().async_remove()


class AnyPrintHubConfigFlow(CertificateStep, config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self._data = {}
        self._printers = {}
        self._entry = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return Options()

    async def async_step_reauth(self, entry_data):
        self._entry = self._get_reauth_entry()
        return await self.async_step_user()

    async def async_step_user(self, user_input=None):
        if not secure_request():
            return self.async_abort(reason="https_required")
        try:
            application = await self.hass.async_add_executor_job(Application.load, storage(self.hass))
        except CloudError:
            return self.async_abort(reason="application_missing")
        errors = {}
        if user_input is not None:
            # An initial login has no entry yet. Use a process-local fingerprint,
            # never email, token or password, for the temporary retry key.
            if self._entry:
                key = self._entry.entry_id
            elif access := user_input.get("access_token", "").strip():
                key = ("access", hash(access))
            else:
                key = ("email", hash(user_input.get("email", "").strip().casefold()))
            deadlines = cooldowns(self.hass)
            if key in deadlines:
                errors["base"] = "rate_limited"
            else:
                try:
                    expected = self._entry.data["account"] if self._entry else None
                    data, rows = await authorize(self.hass, application, user_input, expected)
                except (CloudError, PasswordLoginError) as exc:
                    errors["base"] = exc.reason
                    if exc.reason == "rate_limited":
                        until = exc.retry_at or time.monotonic() + 300
                        deadlines[key] = max(until, deadlines.get(key, 0))
                else:
                    await self.async_set_unique_id(data["account"])
                    if self._entry:
                        self._abort_if_unique_id_mismatch()
                        return self.async_update_reload_and_abort(
                            self._entry, data={**data, "printers": self._entry.data["printers"]},
                            reload_even_if_entry_is_unchanged=True
                        )
                    self._abort_if_unique_id_configured()
                    self._data = data
                    self._printers = {pid: str(row.get("name") or row.get("model") or "Printer")
                                      for pid, row in rows.items()}
                    return await self.async_step_printers()
        profile = (self._entry.data if self._entry else user_input or {}).get("profile", "slicer")
        profiles = [profile] if self._entry else ["slicer", "web", "android"]
        fields = {vol.Required("profile", default=profile): vol.In(profiles)}
        if application.client_id:
            fields[vol.Optional("email")] = str
            fields[vol.Optional("password")] = masked()
        fields[vol.Optional("access_token")] = masked()
        fields[vol.Optional("device_id")] = masked()
        fields[vol.Required("remember_access", default=False)] = bool
        return self.async_show_form(step_id="user", data_schema=vol.Schema(fields), errors=errors)

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_reconfigure_entry()
        runtime = getattr(entry, "runtime_data", None)
        if not runtime or runtime.cloud_status not in {"connected", "partial"}:
            return self.async_abort(reason="cloud_unavailable")
        self._printers = runtime.available_printers
        return await self.async_step_printers(user_input)

    async def async_step_printers(self, user_input=None):
        if not self._printers:
            return self.async_abort(reason="no_printers")
        errors = {}
        if user_input is not None:
            selected = user_input.get("printers")
            if isinstance(selected, list) and selected and all(p in self._printers for p in selected):
                if self.source == config_entries.SOURCE_RECONFIGURE:
                    return self.async_update_reload_and_abort(
                        self._get_reconfigure_entry(), data_updates={"printers": list(dict.fromkeys(selected))}
                    )
                self._data["printers"] = list(dict.fromkeys(selected))
                if self._data.get("profile") == "web":
                    return self._finish(0)
                return await self.async_step_mqtt()
            errors["base"] = "no_printers"
        choices = [{"value": key, "label": title} for key, title in self._printers.items()]
        field = vol.Required("printers")
        if self.source == config_entries.SOURCE_RECONFIGURE:
            previous = self._get_reconfigure_entry().data["printers"]
            field = vol.Required("printers", default=[p for p in previous if p in self._printers])
        return self.async_show_form(step_id="printers", data_schema=vol.Schema({
            field: selector.SelectSelector(selector.SelectSelectorConfig(options=choices, multiple=True))
        }), errors=errors)

    def _finish(self, consent):
        if not self._data.get("printers"):
            return self.async_abort(reason="no_printers")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title="AnyPrintHub", data=self._data, options=self._mqtt_options(consent)
        )


class Options(CertificateStep, config_entries.OptionsFlowWithReload):
    async def async_step_init(self, user_input=None):
        if self.config_entry.data.get("profile") == "web":
            return self.async_abort(reason="cloud_only")
        self._saved = self.config_entry.options
        return await self.async_step_mqtt()

    def _finish(self, consent):
        return self.async_create_entry(data=self._mqtt_options(consent, self.config_entry.options))
