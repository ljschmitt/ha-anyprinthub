"""Account sign-in, explicit printer selection and optional verified MQTT."""

from __future__ import annotations

import asyncio
import time
from functools import partial
from threading import Event

import voluptuous as vol
from aiohttp import DummyCookieJar
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import http, selector
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from . import DOMAIN, storage
from .ca_store import CONSENT_VERSION, ensure_cache
from .cloud import Application, Cloud, CloudError
from .password_login import PasswordLoginError, async_password_login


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
    """Use one disposable cookie-free session. Never persist password or OAuth input."""
    session = async_create_clientsession(
        hass, verify_ssl=True, auto_cleanup=False, cookie_jar=DummyCookieJar()
    )
    try:
        access = credentials.get("access_token", "").strip()
        email = credentials.get("email", "").strip()
        password = credentials.get("password", "")
        if access and (email or password):
            raise CloudError("choose_one")
        if not access:
            if not application.client_id:
                raise CloudError("password_login_unsupported")
            if not email or not password:
                raise CloudError("invalid_auth")
            access = await async_password_login(session, application.client_id, email, password)
        api = Cloud(session, application)
        await api.login(access)
        await api.identify(expected)
        rows = await api.printers()
        if not rows:
            raise CloudError("no_printers")
        return {"account": api.account, "token": api.token}, rows
    finally:
        session.detach()


class CertificateStep:
    """The form always opens unchecked. Only a submitted yes can access the broker."""

    async def async_step_mqtt(self, user_input=None):
        errors = {}
        if user_input is not None:
            if user_input.get("consent") is not True:
                return self._finish(0)
            cancel = Event()
            try:
                await self.hass.async_add_executor_job(
                    partial(ensure_cache, storage(self.hass), consent=True, cancel=cancel)
                )
            except asyncio.CancelledError:
                cancel.set()
                raise
            except (OSError, ValueError, RuntimeError):
                errors["base"] = "ca_failed"
            else:
                return self._finish(CONSENT_VERSION)
        return self.async_show_form(
            step_id="mqtt",
            data_schema=vol.Schema({vol.Required("consent", default=False): bool}),
            errors=errors,
        )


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
            shared = self.hass.data.setdefault(DOMAIN, {})
            if time.monotonic() < shared.get("login_after", 0):
                errors["base"] = "rate_limited"
            else:
                try:
                    expected = self._entry.data["account"] if self._entry else None
                    data, rows = await authorize(self.hass, application, user_input, expected)
                except (CloudError, PasswordLoginError) as exc:
                    errors["base"] = exc.reason
                    if exc.reason == "rate_limited":
                        shared["login_after"] = max(time.monotonic() + 300, getattr(exc, "retry_at", 0))
                else:
                    await self.async_set_unique_id(data["account"])
                    if self._entry:
                        self._abort_if_unique_id_mismatch()
                        return self.async_update_reload_and_abort(self._entry, data_updates=data)
                    self._abort_if_unique_id_configured()
                    self._data = data
                    self._printers = {pid: str(row.get("name") or row.get("model") or "Printer")
                                      for pid, row in rows.items()}
                    return await self.async_step_printers()
        fields = {}
        if application.client_id:
            fields[vol.Optional("email")] = str
            fields[vol.Optional("password")] = masked()
        fields[vol.Optional("access_token")] = masked()
        return self.async_show_form(step_id="user", data_schema=vol.Schema(fields), errors=errors)

    async def async_step_printers(self, user_input=None):
        if not self._printers:
            return self.async_abort(reason="no_printers")
        errors = {}
        if user_input is not None:
            selected = user_input.get("printers")
            if isinstance(selected, list) and selected and all(p in self._printers for p in selected):
                self._data["printers"] = list(dict.fromkeys(selected))
                return await self.async_step_mqtt()
            errors["base"] = "no_printers"
        choices = [{"value": key, "label": title} for key, title in self._printers.items()]
        return self.async_show_form(
            step_id="printers",
            data_schema=vol.Schema({vol.Required("printers"): selector.SelectSelector(
                selector.SelectSelectorConfig(options=choices, multiple=True)
            )}), errors=errors,
        )

    def _finish(self, consent):
        if not self._data.get("printers"):
            return self.async_abort(reason="no_printers")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title="AnyPrintHub", data=self._data, options={"mqtt_consent": consent}
        )


class Options(CertificateStep, config_entries.OptionsFlowWithReload):
    async def async_step_init(self, user_input=None):
        return await self.async_step_mqtt()

    def _finish(self, consent):
        return self.async_create_entry(data={**self.config_entry.options, "mqtt_consent": consent})
