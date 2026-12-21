import asyncio
import tempfile

from custom_components.reliable_telegram.services import EDIT_SCHEMA, SEND_SCHEMA
from homeassistant import bootstrap, config_entries, loader
from homeassistant.components.telegram_bot.services import (
    SERVICE_SCHEMA_EDIT_MESSAGE,
    SERVICE_SCHEMA_SEND_MESSAGE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.service import async_get_all_descriptions


async def main(directory):
    hass = HomeAssistant(directory)
    hass.config.skip_pip = True
    loader.async_setup(hass)
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    assert await bootstrap.async_load_base_functionality(hass)
    result = await hass.config_entries.flow.async_init(
        "reliable_telegram", context={"source": "user"}, data={}
    )
    await hass.async_block_till_done()
    entry = result["result"]
    print(entry.state, hass.states.async_entity_ids("sensor"))
    assert len(hass.states.async_entity_ids("sensor")) == 7
    assert len((await async_get_all_descriptions(hass))["reliable_telegram"]) == 5
    for schema, core, extra in [
        (SEND_SCHEMA, SERVICE_SCHEMA_SEND_MESSAGE, {"chat_id": [1], "resize_keyboard": True}),
        (EDIT_SCHEMA, SERVICE_SCHEMA_EDIT_MESSAGE, {"message_id": 4, "chat_id": 1}),
    ]:
        assert core(schema({"config_entry_id": "bot", "message": "test", **extra}))
    assert await hass.config_entries.async_unload(entry.entry_id)
    print("Core smoke passed")
    await hass.async_stop(force=True)


with tempfile.TemporaryDirectory() as directory:
    asyncio.run(main(directory))
