"""Serialized, copy-on-write queue transitions."""

import asyncio
import logging
import time
from dataclasses import replace
from typing import Any
from uuid import uuid4

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .const import DEFAULTS, DOMAIN, EDIT
from .models import Item, Policy, State
from .retry import Failure, delay
from .storage import Storage

_LOGGER = logging.getLogger(__name__)
UPDATED = f"{DOMAIN}_updated"


class DeliveryQueue:
    """All writers hold lock across the entire read-modify-save sequence."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, storage: Storage) -> None:
        self.hass = hass
        self.entry = entry
        self.storage = storage
        self.state = State()
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.closing = False
        self.worker: asyncio.Task[None] | None = None
        self._logged: dict[str, float] = {}

    @property
    def options(self) -> dict[str, Any]:
        return {**DEFAULTS, **self.entry.options}

    def warn(self, reason: str) -> None:
        now = time.monotonic()
        if now >= self._logged.get(reason, 0):
            _LOGGER.warning("Reliable Telegram queue: %s", reason)
            self._logged[reason] = now + 300

    async def restore(self) -> None:
        state = await self.storage.load()
        self.state = state
        for item in state.pending:
            if item.status == "in_flight":
                state = self.finish(
                    state, item, Failure("ambiguous"), item.last_attempt or time.time()
                )
        if state is not self.state:
            try:
                await self.commit(state)
            except HomeAssistantError as exc:
                raise ConfigEntryNotReady("Cannot save recovered queue") from exc

    async def commit(self, state: State) -> None:
        """Don't release the lock while a cancelled caller's executor write is live."""
        save = self.hass.async_create_task(self.storage.save(state))
        cancelled = False
        try:
            try:
                await asyncio.shield(save)
            except asyncio.CancelledError:
                cancelled = True
                await save
        except HomeAssistantError:
            self.warn("storage write failed")
            raise
        self.state = state
        async_dispatcher_send(self.hass, UPDATED)
        self.wake.set()
        if cancelled:
            raise asyncio.CancelledError

    async def stop(self) -> None:
        self.closing = True
        self.wake.set()
        if self.worker:
            await asyncio.gather(self.worker, return_exceptions=True)
        # An admission that had already started may still be committing.
        async with self.lock:
            pass

    def check_capacity(self, size: int) -> None:
        if self.closing:
            raise HomeAssistantError("Queue is shutting down")
        if size > self.options["capacity"] and size > len(self.state.pending):
            self.warn("queue full, request rejected")
            raise ServiceValidationError("Telegram queue full. No messages accepted.")

    async def enqueue(self, operation: str, payloads: list[dict[str, Any]], policy: Policy) -> None:
        async with self.lock:
            now = time.time()
            new = tuple(Item(uuid4().hex, operation, data, policy, now, now) for data in payloads)
            pending, failed = self.state.pending, self.state.failed
            if operation == EDIT:
                keys = {i.key for i in new}
                if self.options["coalesce_edits"]:
                    pending = tuple(i for i in pending if i.key not in keys)
                # Manual replay of a stale edit could revert a later successful edit.
                failed = tuple(
                    replace(i, status="superseded") if i.key in keys else i for i in failed
                )
            self.check_capacity(len(pending) + len(new))
            await self.commit(replace(self.state, pending=pending + new, failed=failed))

    async def manage(self, action: str) -> None:
        async with self.lock:
            now = time.time()
            state = self.state
            self.check_capacity(len(state.pending))
            if action == "retry_pending":
                state = replace(
                    state,
                    pending=tuple(
                        replace(i, due=now) if i.status == "pending" else i for i in state.pending
                    ),
                )
            elif action == "retry_failed":
                retry = tuple(
                    replace(i, status="pending", attempts=0, due=now, last_attempt=None, error=None)
                    for i in state.failed
                    if i.status == "failed"
                )
                self.check_capacity(len(state.pending) + len(retry))
                state = replace(
                    state,
                    pending=state.pending + retry,
                    failed=tuple(i for i in state.failed if i.status == "superseded"),
                )
            elif action == "clear_failed":
                state = replace(state, failed=())
            else:
                raise ServiceValidationError("Unknown queue operation")
            await self.commit(state)

    def finish(self, state: State, item: Item, error: Failure | None, now: float) -> State:
        """Apply a delivery result without ever reviving a replaced edit."""
        if error and error.retry_after:
            bot = item.key[0]
            cooldowns = {k: v for k, v in state.cooldowns.items() if v > now}
            cooldowns[bot] = max(cooldowns.get(bot, 0), now + error.retry_after)
            state = replace(state, cooldowns=cooldowns)
        pending = tuple(i for i in state.pending if i.id != item.id)
        if error is None:
            return replace(state, pending=pending, sent=state.sent + 1, last_success=now)
        if len(pending) == len(state.pending):
            return state
        exhausted = 0 < item.policy.max_attempts <= item.attempts
        state = replace(state, last_error=error.reason)
        if error.permanent or exhausted:
            self.warn(
                "permanent delivery failure"
                if error.permanent
                else f"retry budget exhausted ({error.reason})"
            )
            # With coalescing disabled a newer edit can already be waiting.
            stale = item.operation == EDIT and any(i.key == item.key for i in pending)
            status = "superseded" if stale else "failed"
            failed = state.failed + (replace(item, status=status, error=error.reason),)
            limit = self.options["failed_limit"]
            if len(failed) > limit:
                self.warn("failed retention full, oldest failed records evicted")
            return replace(state, pending=pending, failed=failed[-limit:])
        self.warn(f"delivery deferred ({error.reason})")
        due = now + max(error.retry_after, delay(item.policy, item.attempts))
        retry = replace(item, error=error.reason, status="pending", due=due)
        return replace(state, pending=tuple(retry if i.id == item.id else i for i in state.pending))
