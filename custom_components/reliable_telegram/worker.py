"""One scheduler, independent bounded send and edit concurrency."""

import asyncio
import logging
import time
from copy import deepcopy
from dataclasses import replace

from homeassistant.exceptions import HomeAssistantError

from .const import BOT, EDIT, SEND
from .models import Item, Key
from .queue import DeliveryQueue
from .retry import Failure, classify

_LOGGER = logging.getLogger(__name__)
SLOTS = {SEND: 4, EDIT: 2}
type Active = dict[Key, tuple[Item, asyncio.Task[Failure | None]]]


async def deliver(queue: DeliveryQueue, item: Item) -> Failure | None:
    """Only the official Telegram integration contacts Telegram."""
    try:
        if queue.options["diagnostic_logging"]:
            _LOGGER.debug("Dispatching %s attempt %d", item.operation, item.attempts)
        if queue.hass.config_entries.async_get_entry(item.key[0]) is None:
            return Failure("permanent")
        async with asyncio.timeout(90):
            await queue.hass.services.async_call(
                BOT, item.operation, deepcopy(item.payload), blocking=True
            )
    except Exception as exc:
        return classify(exc, edit=item.operation == EDIT)
    return None


async def advance(queue: DeliveryQueue, active: Active) -> float | None:
    """Commit completed calls and claim due heads in one atomic write."""
    async with queue.lock:
        if queue.closing:
            return None
        now = time.time()
        state = queue.state
        finished = []
        available = SLOTS.copy()
        for key, (item, task) in active.items():
            if task.done():
                result = Failure("ambiguous") if task.cancelled() else task.result()
                state = queue.finish(state, item, result, now)
                finished.append(key)
            else:
                available[item.operation] -= 1

        seen = active.keys() - set(finished)
        starts: dict[str, Item] = {}
        deadline = None
        for item in state.pending:
            key = item.key
            if key in seen or not available[item.operation]:
                continue
            seen.add(key)
            due = max(item.due, state.cooldowns.get(key[0], 0))
            if due > now:
                deadline = min(deadline, due) if deadline is not None else due
                continue
            available[item.operation] -= 1
            starts[item.id] = replace(
                item, status="in_flight", attempts=item.attempts + 1, last_attempt=now
            )
        if starts:
            state = replace(
                state,
                pending=tuple(starts.get(i.id, i) for i in state.pending),
                retries=state.retries + sum(i.attempts > 1 for i in starts.values()),
            )
        if state is not queue.state:
            await queue.commit(state)
        for key in finished:
            del active[key]
        for item in starts.values():
            if queue.closing:
                break
            task = queue.entry.async_create_background_task(
                queue.hass, deliver(queue, item), "Telegram delivery", eager_start=False
            )
            active[item.key] = (item, task)
            task.add_done_callback(lambda _: queue.wake.set())
        return deadline


async def run(queue: DeliveryQueue) -> None:
    active: Active = {}
    try:
        while not queue.closing:
            queue.wake.clear()
            try:
                deadline = await advance(queue, active)
            except HomeAssistantError:
                # Keep task results for a later commit. Never resend to fix a disk error.
                deadline = time.time() + 30
            if queue.closing:
                break
            timeout = None if deadline is None else max(0, deadline - time.time())
            try:
                async with asyncio.timeout(timeout):
                    await queue.wake.wait()
            except TimeoutError:
                pass
    finally:
        tasks = [task for _, task in active.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
