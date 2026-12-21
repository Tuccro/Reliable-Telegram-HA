"""Push aggregate queue changes to diagnostic entities."""

import time
from datetime import UTC, datetime, timedelta

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from . import ReliableEntry
from .const import DOMAIN, NAME
from .queue import UPDATED

AGE = "oldest_pending_message_age"
KEYS = (
    "pending_messages",
    "failed_messages",
    "sent_messages",
    "retry_count",
    "last_success",
    "last_error",
    AGE,
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ReliableEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities(QueueSensor(entry, key) for key in KEYS)


class QueueSensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: ReliableEntry, key: str) -> None:
        self.queue = entry.runtime_data
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)}, name=NAME, entry_type=DeviceEntryType.SERVICE
        )
        if key == "last_success":
            self._attr_device_class = SensorDeviceClass.TIMESTAMP
        elif key == AGE:
            self._attr_device_class = SensorDeviceClass.DURATION
            self._attr_native_unit_of_measurement = UnitOfTime.SECONDS

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, UPDATED, self.async_write_ha_state)
        )
        if self.translation_key == AGE:
            self.async_on_remove(
                async_track_time_interval(self.hass, self.update_age, timedelta(minutes=1))
            )

    @callback
    def update_age(self, now: datetime) -> None:
        if self.queue.state.pending:
            self.async_write_ha_state()

    @property
    def native_value(self) -> int | str | datetime | None:
        state = self.queue.state
        match self.translation_key:
            case "pending_messages":
                return len(state.pending)
            case "failed_messages":
                return len(state.failed)
            case "sent_messages":
                return state.sent
            case "retry_count":
                return state.retries
            case "last_success":
                return (
                    datetime.fromtimestamp(state.last_success, UTC) if state.last_success else None
                )
            case "last_error":
                return state.last_error
            case _:
                if not state.pending:
                    return 0
                return max(0, int(time.time() - min(i.created for i in state.pending)))
