"""Register the bundled card once for this Home Assistant instance."""

import asyncio
from pathlib import Path

from homeassistant.components import frontend
from homeassistant.components.http import StaticPathConfig

from . import DOMAIN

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
        shared["card_registered"] = True
