"""Integration tests for the durable worker."""

import asyncio
import json
from unittest.mock import patch

import httpx
import pytest
from custom_components.reliable_telegram.const import BOT, EDIT, SEND
from custom_components.reliable_telegram.diagnostics import async_get_config_entry_diagnostics
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from telegram.error import BadRequest, RetryAfter


async def test_first_attempt(hass, entry, bot, call, until):
    queue = entry.runtime_data
    await call(title="Hi", inline_keyboard=[["Button:/test"]], max_attempts=3)
    await until(lambda: queue.state.sent == 1)
    assert dict(bot.calls[0].data) == {
        "message": "hello",
        "title": "Hi",
        "inline_keyboard": [["Button:/test"]],
        "config_entry_id": "bot",
        "chat_id": [42],
    }
    assert not queue.state.pending
    assert queue.state.last_success
    assert len(hass.states.async_entity_ids("sensor")) == 7


async def test_fifo_and_partial_multi_chat(entry, bot, call, until):
    queue = entry.runtime_data
    bot.effects["outage"] = [httpx.ConnectError("DNS failure")]
    await call("outage", chat_id=[1, 2, 2], initial_delay=60)
    await until(lambda: queue.state.sent == 1 and queue.state.last_error == "transient")
    await call("restored", chat_id=1)
    await call("independent", chat_id=3)
    await until(lambda: queue.state.sent == 2)
    assert bot.messages == ["outage", "outage", "independent"]
    assert queue.state.pending[0].policy.max_attempts == 0
    await call(op="retry_pending")
    await until(lambda: queue.state.sent == 4)
    assert [c.data["chat_id"] for c in bot.calls] == [[1], [2], [3], [1], [1]]
    assert bot.messages[-2:] == ["outage", "restored"]
    assert queue.state.retries == 1


async def test_finite_override_and_management(entry, bot, call, until):
    queue = entry.runtime_data
    bot.effects["edit"] = [httpx.ReadTimeout("timeout")] * 2
    await call("edit", EDIT, message_id="3", max_attempts=2, multiplier=3, max_delay=40)
    await until(lambda: queue.state.last_error == "ambiguous")
    assert queue.state.pending[0].policy.multiplier == 3
    assert "multiplier" not in bot.calls[0].data
    await call(op="retry_pending")
    await until(lambda: queue.state.failed)
    assert queue.state.failed[0].attempts == 2
    await call(op="retry_failed")
    await until(lambda: queue.state.sent == 1)
    assert not queue.state.failed
    bot.effects["unknown"] = [HomeAssistantError("opaque")]
    await call("unknown", max_attempts=1)
    await until(lambda: queue.state.failed)
    assert queue.state.failed[0].attempts == 1
    await call(op="clear_failed")
    assert not queue.state.failed


async def test_permanent_redaction_and_retention(hass, entry, bot, call, until, caplog):
    queue = entry.runtime_data
    hass.config_entries.async_update_entry(
        entry, options={"failed_limit": 1, "diagnostic_logging": True}
    )
    bot.effects["sensitive message"] = [BadRequest("secret exception text")]
    bot.effects["bad"] = [ServiceValidationError("invalid chat")]
    await call("sensitive message", chat_id=12345678)
    await call("bad", chat_id=12345678)
    await call("ok", chat_id=12345678)
    await until(lambda: queue.state.sent == 1)
    assert len(queue.state.failed) == 1
    assert queue.state.failed[0].payload["message"] == "bad"
    report = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    logs = " ".join(r.getMessage() for r in caplog.records if "reliable_telegram" in r.name)
    for value in ("secret exception text", "sensitive message", "12345678"):
        assert value not in report + logs
    assert "secret exception text" not in await hass.async_add_executor_job(
        queue.storage.path.read_text
    )
    with pytest.raises(ServiceValidationError):
        await call("123456789:" + "A" * 35)


async def test_rate_limit_persists_across_reload(hass, entry, bot, call, until):
    queue = entry.runtime_data
    bot.effects["hello"] = [RetryAfter(90)]
    await call(max_delay=10)
    await until(lambda: queue.state.last_error == "rate_limited")
    old = queue.state.pending[0]
    assert old.due >= old.last_attempt + 90
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert queue.worker.done()
    current = entry.runtime_data
    assert current.state.pending == (old,)
    await call(op="retry_pending")
    await call("another", chat_id=2)
    assert current.state.cooldowns["bot"] >= old.due
    assert bot.messages == ["hello"]


async def test_unavailable_then_restart(hass, entry, bot, call, until):
    hass.services.async_remove(BOT, SEND)
    queue = entry.runtime_data
    await call()
    await until(lambda: queue.state.last_error == "unavailable")
    previous = queue.state.pending
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.runtime_data.state.pending == previous
    hass.services.async_register(BOT, SEND, bot.handle)
    await call(op="retry_pending")
    await until(lambda: entry.runtime_data.state.sent == 1)
    assert entry.runtime_data.state.retries == 1


async def test_interrupted_attempt(hass, entry, bot, call, until):
    bot.effects["hello"] = [asyncio.Event()]
    await call(max_attempts=1)
    await until(lambda: bot.calls)
    old = entry.runtime_data
    assert old.state.pending[0].status == "in_flight"
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert old.worker.done()
    failed = entry.runtime_data.state.failed[0]
    assert failed.error == "ambiguous"
    assert failed.attempts == 1
    assert bot.messages == ["hello"]


async def test_latest_edit_and_fresh_budget(entry, bot, call, until):
    queue = entry.runtime_data
    bot.effects["old"] = [httpx.ConnectError("offline")]
    bot.effects["new"] = [httpx.ConnectError("offline")]
    await call("old", EDIT, message_id="7")
    await until(lambda: queue.state.last_error)
    assert queue.state.pending[0].policy.max_attempts == 3
    await call("new", EDIT, message_id=7, max_attempts=2)
    await until(lambda: len(bot.calls) == 2 and queue.state.pending[0].error)
    assert len(queue.state.pending) == 1
    assert queue.state.pending[0].attempts == 1
    await call(op="retry_pending")
    await until(lambda: queue.state.sent == 1)
    assert bot.messages == ["old", "new", "new"]


async def test_inflight_edit_does_not_block_send_or_revive(entry, bot, call, until):
    queue = entry.runtime_data
    release = asyncio.Event()
    bot.effects["old"] = [release]
    await call("old", EDIT, message_id=7)
    await until(lambda: bot.calls)
    await call("new", EDIT, message_id=7)
    await call("alert")
    await until(lambda: queue.state.sent == 1)
    assert bot.messages == ["old", "alert"]
    release.set()
    await until(lambda: not queue.state.pending)
    assert bot.messages == ["old", "alert", "new"]


async def test_capacity_concurrency_and_rollback(hass, entry, bot, call, until):
    queue = entry.runtime_data
    hass.config_entries.async_update_entry(entry, options={"capacity": 5})
    bot.effects["first"] = [asyncio.Event()]
    await call("first")
    await until(lambda: bot.calls)
    await asyncio.gather(*(call(str(i)) for i in range(3)))
    with pytest.raises(ServiceValidationError):
        await call(chat_id=[2, 3])
    assert [i.payload["message"] for i in queue.state.pending] == ["first", "0", "1", "2"]
    with patch.object(queue.storage, "_write", side_effect=OSError):
        with pytest.raises(HomeAssistantError):
            await call("lost")
    assert await queue.storage.load() == queue.state
    assert len(queue.state.pending) == 4


async def test_result_storage_failure_does_not_resend(entry, bot, call, until):
    queue = entry.runtime_data
    release = asyncio.Event()
    bot.effects["hello"] = [release]
    await call()
    await until(lambda: bot.calls)
    with patch.object(queue.storage, "_write", side_effect=OSError) as save:
        release.set()
        await until(lambda: save.called and not queue.lock.locked())
        assert queue.state.pending[0].status == "in_flight"
    queue.wake.set()
    await until(lambda: queue.state.sent == 1)
    assert bot.messages == ["hello"]


async def test_unchanged_edit(entry, bot, call, until):
    bot.effects["same"] = [BadRequest("Message is not modified")]
    await call("same", EDIT, message_id="4")
    await until(lambda: entry.runtime_data.state.sent == 1)
    assert not entry.runtime_data.state.failed
