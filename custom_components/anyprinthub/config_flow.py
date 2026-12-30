"""Set up a read-only printer observer. No account data is requested."""

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow
from homeassistant.const import CONF_DEVICE_ID

from . import DOMAIN
from .observer import printers


class AnyPrintHubConfigFlow(ConfigFlow, domain=DOMAIN):
    """Select one existing local source device per entry."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        choices = printers(self.hass)
        if not choices:
            return self.async_abort(reason="no_printers")

        if user_input is not None and user_input.get(CONF_DEVICE_ID) in choices:
            device_id = user_input[CONF_DEVICE_ID]
            await self.async_set_unique_id(f"observer_{device_id}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=choices[device_id], data={CONF_DEVICE_ID: device_id}
            )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_DEVICE_ID): vol.In(choices)}),
        )
