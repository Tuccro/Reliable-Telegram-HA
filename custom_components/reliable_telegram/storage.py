"""Atomic private snapshots. Propagate write failures to the admitting service."""

import json
import math
from dataclasses import asdict
from pathlib import Path

import probatio as p
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.json import save_json

from .const import DOMAIN, EDIT, POLICY_FIELDS, SEND
from .models import Item, Policy, State

VERSION = 1


class Storage:
    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self.path = Path(hass.config.path(f"{DOMAIN}.{entry_id}.json"))

    async def load(self) -> State:
        try:
            return await self.hass.async_add_executor_job(self._read)
        except OSError:
            raise ConfigEntryNotReady("Cannot read Telegram queue") from None
        except (
            TypeError,
            ValueError,
            KeyError,
            IndexError,
            AttributeError,
            OverflowError,
            p.Invalid,
        ):
            raise ConfigEntryError(
                "Invalid or unsupported Telegram queue snapshot. File preserved."
            ) from None

    def _read(self) -> State:
        try:
            raw = json.loads(self.path.read_bytes())
        except FileNotFoundError:
            return State()
        # Add migrations here before constructing the current dataclasses.
        if raw["version"] != VERSION:
            raise ValueError
        data = raw["state"]
        ids: set[str] = set()
        if any(type(data[k]) is not int or data[k] < 0 for k in ("sent", "retries")):
            raise ValueError
        if not all(math.isfinite(v) for v in data["cooldowns"].values()):
            raise ValueError
        if data["last_success"] is not None and not math.isfinite(data["last_success"]):
            raise ValueError
        for name in ("pending", "failed"):
            items = []
            for record in data[name]:
                item = Item(**{**record, "policy": Policy(**record["policy"])})
                if item.operation not in (SEND, EDIT) or item.status not in (
                    ("pending", "in_flight") if name == "pending" else ("failed", "superseded")
                ):
                    raise ValueError
                bot, chat, message = item.key
                if (
                    item.id in ids
                    or not isinstance(item.id, str)
                    or not isinstance(bot, str)
                    or not isinstance(chat, int)
                    or not isinstance(item.payload["message"], str)
                    or (
                        item.operation == SEND
                        and (message is not None or item.payload["chat_id"] != [chat])
                    )
                    or (
                        item.operation == EDIT
                        and (not isinstance(message, int) or item.payload["chat_id"] != chat)
                    )
                    or not math.isfinite(item.created)
                    or not math.isfinite(item.due)
                    or (item.last_attempt is not None and not math.isfinite(item.last_attempt))
                    or type(item.attempts) is not int
                    or item.attempts < 0
                    or (item.status == "in_flight" and not item.attempts)
                    or any(
                        validate(record["policy"][key]) != record["policy"][key]
                        for key, validate in POLICY_FIELDS.items()
                    )
                ):
                    raise ValueError
                ids.add(item.id)
                items.append(item)
            data[name] = tuple(items)
        return State(**data)

    def _write(self, state: State) -> None:
        save_json(
            str(self.path),
            {"version": VERSION, "state": asdict(state)},
            private=True,
            atomic_writes=True,
        )

    async def save(self, state: State) -> None:
        try:
            await self.hass.async_add_executor_job(self._write, state)
        except HomeAssistantError, OSError, TypeError, ValueError:
            raise HomeAssistantError("Could not persist Telegram queue") from None

    async def remove(self) -> None:
        await self.hass.async_add_executor_job(self.path.unlink, True)
