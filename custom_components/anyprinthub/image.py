"""Load HA previews and small local thumbnails without Cloud credentials on image requests."""

import asyncio
from datetime import UTC, datetime
from io import BytesIO
import re
import time
from urllib.parse import urlsplit

import aiohttp
from PIL import Image, UnidentifiedImageError
from homeassistant.components.image import ImageEntity
from homeassistant.core import callback

from .telemetry import ACTIVE

MAX_IMAGE = 3 * 1024 * 1024
# Exact HTTPS origins observed in the manufacturer's signed project list.
IMAGE_HOSTS = {f"{name}.s3.us-east-2.amazonaws.com"
               for name in ("cloud-slice-prod", "cloud-service-private", "workbentch")}


def allowed_image(url):
    if not isinstance(url, str) or not 1 <= len(url) <= 4096 or "\\" in url or not url.isprintable():
        return False
    try:
        parts = urlsplit(url)
        manufacturer = r"(?:[a-z0-9-]+\.)*(?:anycubic\.com|anycubic3d\.com|makeronline\.com)"
        return bool(parts.scheme == "https" and parts.hostname and not parts.fragment
                    and parts.username is None and parts.port in (None, 443)
                    and (parts.hostname in IMAGE_HOSTS or re.fullmatch(manufacturer, parts.hostname)))
    except ValueError:
        return False


def thumbnail(data, small=False):
    """Strip metadata, bound decoded size and accept only single raster images."""
    try:
        with Image.open(BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as img:
            if img.width * img.height > 8_000_000 or getattr(img, "is_animated", False):
                return None
            img.thumbnail((144, 144) if small else (768, 768))
            clean = img.convert("RGBA")
            clean.info.clear()
            out = BytesIO()
            clean.save(out, format="PNG")
            return out.getvalue()
    except (OSError, ValueError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError):
        return None


async def load_picture(runtime, url, small=False):
    if not allowed_image(url) or runtime._closed:
        return None
    try:
        async with runtime.session.get(
            url, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=10)
        ) as response:
            if response.status != 200 or (response.content_length or 0) > MAX_IMAGE:
                return None
            data = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                data.extend(chunk)
                if len(data) > MAX_IMAGE:
                    return None
        return await runtime.hass.async_add_executor_job(thumbnail, data, small)
    except (aiohttp.ClientError, OSError, TimeoutError, ValueError, RuntimeError):
        return None


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(JobImage(hass, entry, pid) for pid in entry.data["printers"])


class JobImage(ImageEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "job_image_url"
    _attr_content_type = "image/png"

    def __init__(self, hass, entry, pid):
        super().__init__(hass, verify_ssl=True)
        self.runtime = entry.runtime_data
        self.pid = pid
        self._attr_device_info = self.runtime.device_info(pid)
        self._attr_unique_id = f"{entry.entry_id}_{pid}_job_image_url"
        self._attr_available = False
        self._source = None
        self._data = None
        self._retry = 0
        self._lock = asyncio.Lock()

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.runtime.listeners.add(self._update)
        self.async_on_remove(lambda: self.runtime.listeners.discard(self._update))
        self._update()

    def _active(self):
        runtime, pid = self.runtime, self.pid
        job = runtime.jobs.get(pid, {})
        key, url = str(job.get("id")), job.get("img")
        status, attrs = runtime.snapshot(pid)
        if (not runtime._closed and status == "online" and attrs.get("work_state") == "busy"
                and pid in runtime._busy and attrs.get("job_state") in ACTIVE | {"paused"}
                and str(job.get("printer_id")) == pid and key == runtime._tracked.get(pid)
                and re.fullmatch(r"[1-9][0-9]{0,19}", key) and allowed_image(url)):
            return key, url
        return None

    @callback
    def _update(self):
        source = self._active()
        if self._source == source:
            return
        self._source = source
        self._data = None
        self._retry = 0
        self._attr_available = source is not None
        self._attr_image_last_updated = datetime.now(UTC) if source else None
        self.async_write_ha_state()

    async def async_image(self):
        async with self._lock:
            source = self._source
            if not source or source != self._active():
                return None
            if self._data or time.monotonic() < self._retry:
                return self._data
            self._retry = time.monotonic() + 60
            clean = await load_picture(self.runtime, source[1])
            if source != self._source or source != self._active():
                return None
            self._data = clean
            return clean
