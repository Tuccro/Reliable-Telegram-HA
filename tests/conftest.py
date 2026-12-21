"""Use Core's real service registry and replace the network boundary."""

import asyncio
from collections.abc import Callable
from typing import Any

import pytest
from custom_components.reliable_telegram.const import BOT, DOMAIN, EDIT, SEND
from homeassistant.core import HomeAssistant, ServiceCall
from pytest_homeassistant_custom_component.common import MockConfigEntry


@pytest.fixture(autouse=True)
def custom_integrations(enable_custom_integrations) -> None:
    pass


@pytest.fixture
def hass_config_dir(tmp_path) -> str:
    return str(tmp_path)


class Telegram:
    def __init__(self) -> None:
        self.calls: list[ServiceCall] = []
        self.effects: dict[str, list[Exception | asyncio.Event | None]] = {}

    async def handle(self, call: ServiceCall) -> None:
        self.calls.append(call)
        if effects := self.effects.get(call.data["message"]):
            effect = effects.pop(0)
            if isinstance(effect, Exception):
                raise effect
            if isinstance(effect, asyncio.Event):
                await effect.wait()

    @property
    def messages(self) -> list[str]:
        return [call.data["message"] for call in self.calls]


@pytest.fixture
def bot(hass: HomeAssistant) -> Telegram:
    fake = Telegram()
    MockConfigEntry(
        domain=BOT,
        entry_id="bot",
        subentries_data=[
            {
                "subentry_type": "allowed_chat_ids",
                "data": {"chat_id": 42},
                "title": "Test",
                "unique_id": "42",
                "subentry_id": "sub",
            }
        ],
    ).add_to_hass(hass)
    for op in (SEND, EDIT):
        hass.services.async_register(BOT, op, fake.handle)
    return fake


@pytest.fixture
async def entry(hass: HomeAssistant, bot: Telegram):
    entry = MockConfigEntry(domain=DOMAIN)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry
    if hass.config_entries.async_loaded_entries(DOMAIN):
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.fixture
def call(hass: HomeAssistant) -> Callable:
    async def invoke(message: str = "hello", op: str = SEND, **data: Any) -> None:
        if op in (SEND, EDIT):
            data["message"] = message
        await hass.services.async_call(DOMAIN, op, data, blocking=True)

    return invoke


@pytest.fixture
def until() -> Callable:
    async def wait(condition: Callable[[], bool]) -> None:
        async with asyncio.timeout(2):
            while not condition():  # noqa: ASYNC110 - yield to executor and background tasks
                await asyncio.sleep(0)

    return wait
