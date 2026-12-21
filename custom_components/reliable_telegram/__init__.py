"""Persistent Telegram action queue."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .queue import DeliveryQueue
from .services import register_services
from .storage import Storage
from .worker import run

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SENSOR]
type ReliableEntry = ConfigEntry[DeliveryQueue]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ReliableEntry) -> bool:
    queue = DeliveryQueue(hass, entry, Storage(hass, entry.entry_id))
    await queue.restore()
    entry.runtime_data = queue
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def shutdown(event: Event) -> None:
        await queue.stop()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, shutdown))
    queue.worker = entry.async_create_background_task(
        hass, run(queue), "Reliable Telegram delivery"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ReliableEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.stop()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ReliableEntry) -> None:
    await Storage(hass, entry.entry_id).remove()
