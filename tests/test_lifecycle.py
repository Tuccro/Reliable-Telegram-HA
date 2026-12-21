"""Check the boundary between active admissions, cancellation and shutdown."""

import asyncio

import pytest
from homeassistant.exceptions import HomeAssistantError


async def test_cancelled_admission_finishes_write_before_unload(entry, call, monkeypatch):
    queue = entry.runtime_data
    started = asyncio.Event()
    release = asyncio.Event()
    save = queue.storage.save

    async def pause(state):
        started.set()
        await release.wait()
        await save(state)

    monkeypatch.setattr(queue.storage, "save", pause)
    admission = asyncio.create_task(call("retained"))
    await started.wait()
    admission.cancel()
    stop = asyncio.create_task(queue.stop())
    await asyncio.sleep(0)
    assert not stop.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await admission
    await stop
    assert queue.worker.done()
    assert (await queue.storage.load()).pending[0].payload["message"] == "retained"
    with pytest.raises(HomeAssistantError):
        await call("too late")
