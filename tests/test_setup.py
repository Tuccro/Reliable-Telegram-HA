"""UI, service and persistence contracts."""

import asyncio
import json

import httpx
import pytest
from custom_components.reliable_telegram.const import BOT, DEFAULTS, DOMAIN, EDIT, SEND
from custom_components.reliable_telegram.storage import Storage
from homeassistant.components.telegram_bot.services import (
    SERVICE_SCHEMA_EDIT_MESSAGE,
    SERVICE_SCHEMA_SEND_MESSAGE,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service import async_get_all_descriptions


async def test_config_and_options(hass, bot):
    flows = hass.config_entries.flow
    form = await flows.async_init(DOMAIN, context={"source": "user"})
    assert form["type"] == FlowResultType.FORM
    result = await flows.async_configure(form["flow_id"], {})
    await hass.async_block_till_done()
    entry = result["result"]
    assert not entry.data
    assert (await flows.async_init(DOMAIN, context={"source": "user"}))[
        "type"
    ] == FlowResultType.ABORT
    options = hass.config_entries.options
    form = await options.async_init(entry.entry_id)
    invalid = await options.async_configure(form["flow_id"], {**DEFAULTS, "max_delay": 2})
    assert invalid["errors"] == {"max_delay": "delay_order"}
    await options.async_configure(form["flow_id"], {**DEFAULTS, "send_max_attempts": 2})
    assert entry.runtime_data.options["send_max_attempts"] == 2
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_service_forms_and_forwarded_fields(hass, bot, call, entry, until):
    descriptions = (await async_get_all_descriptions(hass))[DOMAIN]
    assert set(descriptions) == {SEND, EDIT, "retry_pending", "retry_failed", "clear_failed"}
    entity = er.async_get(hass).async_get_or_create(
        "notify",
        BOT,
        "bot_42",
        config_entry=hass.config_entries.async_get_entry("bot"),
        config_subentry_id="sub",
    )
    await call(
        entity_id=entity.entity_id,
        parse_mode="html",
        disable_notification=True,
        disable_web_page_preview=True,
        keyboard=["a,b"],
        resize_keyboard=True,
        one_time_keyboard=True,
        reply_to_message_id=3,
        message_thread_id=5,
        message_tag="test",
    )
    await call("edit", EDIT, chat_id=42, message_id="4", inline_keyboard=["Yes:/ok"], title="test")
    await until(lambda: entry.runtime_data.state.sent == 2)
    by_service = {c.service: dict(c.data) for c in bot.calls}
    assert by_service[SEND]["chat_id"] == [42]
    assert by_service[SEND]["one_time_keyboard"] is True
    assert SERVICE_SCHEMA_SEND_MESSAGE(by_service[SEND]) == by_service[SEND]
    assert SERVICE_SCHEMA_EDIT_MESSAGE(by_service[EDIT]) == by_service[EDIT]
    assert hass.states.get("sensor.reliable_telegram_sent_messages").state == "2"


async def test_missing_target_and_invalid_policy(entry, call):
    with pytest.raises(ServiceValidationError):
        await call(config_entry_id="wrong")
    with pytest.raises(ServiceValidationError):
        await call(initial_delay=60, max_delay=10)
    assert not entry.runtime_data.state.pending


async def test_rendered_snapshot_and_retries(hass, bot, entry, call, until):
    queue = entry.runtime_data
    keyboard = [[["label", "/ok"]]]
    bot.effects["hello"] = [httpx.ConnectTimeout("offline")] * 4
    await call(inline_keyboard=keyboard)
    keyboard[0][0][0] = "changed"
    await until(lambda: queue.state.last_error)
    hass.config_entries.async_update_entry(entry, options={"send_max_attempts": 1})
    for n in range(2, 6):
        await call(op="retry_pending")
        await until(
            lambda n=n: (
                len(bot.calls) == n
                and (not queue.state.pending or queue.state.pending[0].status == "pending")
            )
        )
    assert queue.state.sent == 1
    assert all(c.data["inline_keyboard"][0][0][0] == "label" for c in bot.calls)


async def test_invalid_version_preserved(hass):
    storage = Storage(hass, "invalid")
    data = json.dumps({"version": 20})
    await hass.async_add_executor_job(storage.path.write_text, data)
    with pytest.raises(ConfigEntryError):
        await storage.load()
    assert await hass.async_add_executor_job(storage.path.read_text) == data


async def test_failed_inflight_edit_superseded(entry, bot, call, until):
    queue = entry.runtime_data
    release = asyncio.Event()

    async def handle(call):
        bot.calls.append(call)
        if call.data["message"] == "old":
            await release.wait()
            raise httpx.ConnectError("offline")

    queue.hass.services.async_register(BOT, EDIT, handle)
    await call("old", EDIT, message_id=9)
    await until(lambda: bot.calls)
    await call("replacement", EDIT, message_id=9)
    release.set()
    await until(lambda: queue.state.sent == 1)
    assert not queue.state.pending and not queue.state.failed
    assert bot.messages == ["old", "replacement"]


async def test_removal_deletes_snapshot(hass, entry, bot, call, until):
    queue = entry.runtime_data
    await call()
    await until(lambda: queue.state.sent)
    assert await hass.async_add_executor_job(queue.storage.path.exists)
    await hass.config_entries.async_remove(entry.entry_id)
    assert not await hass.async_add_executor_job(queue.storage.path.exists)


async def test_scheduler_respects_due_time(entry, bot, call, until, monkeypatch):
    from types import SimpleNamespace

    from custom_components.reliable_telegram import worker

    queue = entry.runtime_data
    bot.effects["schedule"] = [httpx.ConnectError("offline")]
    await call("schedule", initial_delay=30)
    await until(lambda: queue.state.last_error)
    deadline = queue.state.pending[0].due
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: deadline - 1))
    await call("independent", chat_id=100)
    await until(lambda: queue.state.sent == 1)
    assert bot.messages == ["schedule", "independent"]
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: deadline))
    queue.wake.set()
    await until(lambda: queue.state.sent == 2)
    assert bot.messages == ["schedule", "independent", "schedule"]


async def test_disable_coalescing_and_skip_stale_failure(hass, entry, bot, call, until):
    queue = entry.runtime_data
    hass.config_entries.async_update_entry(entry, options={"coalesce_edits": False})
    bot.effects["first"] = [httpx.ConnectError("offline"), httpx.ConnectError("offline")]
    await call("first", EDIT, message_id=10, max_attempts=2)
    await until(lambda: queue.state.last_error)
    await call("second", EDIT, message_id=10)
    assert len(queue.state.pending) == 2
    await call(op="retry_pending")
    await until(lambda: queue.state.sent == 1)
    assert bot.messages == ["first", "first", "second"]
    assert queue.state.failed[0].status == "superseded"
    await call(op="retry_failed")
    assert not queue.state.pending


@pytest.mark.parametrize("value", [0.1, -1, False])
async def test_invalid_attempts(entry, call, value):
    import probatio as p

    with pytest.raises(p.Invalid):
        await call(max_attempts=value)
    assert not entry.runtime_data.state.pending


async def test_core_templates_render_once(hass, entry, bot, call, until):
    from homeassistant.helpers.service import async_call_from_config

    queue = entry.runtime_data
    hass.states.async_set("sensor.voltage", "230")
    bot.effects["Voltage 230"] = [httpx.ConnectError("offline")]
    await async_call_from_config(
        hass,
        {
            "action": "reliable_telegram.send_message",
            "data": {"message": "Voltage {{ states('sensor.voltage') }}", "chat_id": "{{ 42 }}"},
        },
        blocking=True,
    )
    await until(lambda: queue.state.last_error)
    hass.states.async_set("sensor.voltage", "228")
    await call(op="retry_pending")
    await until(lambda: queue.state.sent == 1)
    assert bot.messages == ["Voltage 230", "Voltage 230"]
