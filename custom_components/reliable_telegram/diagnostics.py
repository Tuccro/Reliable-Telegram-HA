"""Allowlist aggregate telemetry. No queue payloads, identifiers or exception text."""

from typing import Any

from homeassistant.core import HomeAssistant

from . import ReliableEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ReliableEntry
) -> dict[str, Any]:
    queue = entry.runtime_data
    state = queue.state
    return {
        "options": queue.options,
        "pending": len(state.pending),
        "in_flight": sum(i.status == "in_flight" for i in state.pending),
        "failed": len(state.failed),
        "superseded": sum(i.status == "superseded" for i in state.failed),
        "sent": state.sent,
        "retries": state.retries,
        "last_success": state.last_success,
        "last_error": state.last_error,
    }
