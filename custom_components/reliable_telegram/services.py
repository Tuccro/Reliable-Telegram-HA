"""Validate rendered actions and normalize targets before queueing."""

import json
import re

import probatio as p
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.target import TargetSelection, async_extract_referenced_entity_ids

from .const import BOT, DOMAIN, EDIT, POLICY_FIELDS, SEND, whole_number
from .models import Policy
from .queue import DeliveryQueue

COMMON = {
    p.Optional("config_entry_id"): cv.string,
    p.Optional("entity_id"): p.All(p.EnsureList(), [cv.string]),
    p.Required("message"): cv.string,
    p.Optional("title"): cv.string,
    p.Optional("parse_mode"): p.In(["html", "markdown", "markdownv2", "plain_text"]),
    p.Optional("inline_keyboard"): p.EnsureList(),
    p.Optional("disable_web_page_preview"): cv.boolean,
    **{p.Optional(k): v for k, v in POLICY_FIELDS.items()},
}
SEND_SCHEMA = p.Schema(
    {
        **COMMON,
        p.Optional("chat_id"): p.All(p.EnsureList(), [whole_number]),
        p.Optional("keyboard"): p.All(p.EnsureList(), [cv.string]),
        p.Optional("disable_notification"): cv.boolean,
        p.Optional("resize_keyboard"): cv.boolean,
        p.Optional("one_time_keyboard"): cv.boolean,
        p.Optional("message_tag"): cv.string,
        p.Optional("message_thread_id"): whole_number,
        p.Optional("reply_to_message_id"): whole_number,
    }
)
EDIT_SCHEMA = p.Schema(
    {
        **COMMON,
        p.Optional("chat_id"): whole_number,
        p.Required("message_id"): p.All(whole_number, p.Range(min=1)),
    }
)


def targets(call: ServiceCall) -> list[tuple[str, int]]:
    """Pin bot and chat, including defaults and notify entities, while offline."""
    hass = call.hass
    data = call.data
    result: dict[tuple[str, int], None] = {}
    entries = {e.entry_id: e for e in hass.config_entries.async_entries(BOT)}
    if "entity_id" in data and not data["entity_id"]:
        raise ServiceValidationError("Empty Telegram entity list")
    if data.get("entity_id"):
        selection = async_extract_referenced_entity_ids(hass, TargetSelection(data))
        registry = er.async_get(hass)
        for entity_id in selection.referenced | selection.indirectly_referenced:
            entity = registry.async_get(entity_id)
            if not entity or entity.platform != BOT or not entity_id.startswith("notify."):
                raise ServiceValidationError("Expected a Telegram notify entity")
            entry = entries.get(entity.config_entry_id)
            sub = entry.subentries.get(entity.config_subentry_id) if entry else None
            if not entry or not sub or "chat_id" not in sub.data:
                raise ServiceValidationError("Missing Telegram chat configuration")
            result[entry.entry_id, int(sub.data["chat_id"])] = None
        if not result:
            raise ServiceValidationError("No Telegram notify targets resolved")

    chats = data.get("chat_id", [])
    if "chat_id" in data and not chats:
        raise ServiceValidationError("Empty or invalid Telegram chat")
    if "config_entry_id" in data or chats or not result:
        bot_id = data.get("config_entry_id")
        if bot_id is None and len(entries) == 1:
            bot_id = next(iter(entries))
        if bot_id not in entries:
            raise ServiceValidationError("Specify an existing Telegram bot config_entry_id")
        if isinstance(chats, int):
            chats = [chats]
        if not chats and not result:
            sub = next(iter(entries[bot_id].subentries.values()), None)
            if not sub or "chat_id" not in sub.data:
                raise ServiceValidationError("No default Telegram chat configured")
            chats = [int(sub.data["chat_id"])]
        for chat in chats:
            result[bot_id, chat] = None
    return list(result)


def active_queue(hass: HomeAssistant) -> DeliveryQueue:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if len(entries) != 1:
        raise ServiceValidationError("Reliable Telegram is not loaded")
    return entries[0].runtime_data


async def handle_action(call: ServiceCall) -> None:
    queue = active_queue(call.hass)
    payload = dict(call.data)
    options = queue.options
    defaults = {
        **options,
        "max_attempts": options[
            "send_max_attempts" if call.service == SEND else "edit_max_attempts"
        ],
    }
    policy = Policy(**{key: payload.pop(key, defaults[key]) for key in POLICY_FIELDS})
    if policy.initial_delay > policy.max_delay:
        raise ServiceValidationError("Initial delay exceeds maximum delay")
    payload.pop("entity_id", None)
    try:
        encoded = json.dumps(payload, allow_nan=False)
    except TypeError, ValueError:
        raise ServiceValidationError("Telegram parameters must be JSON serializable") from None
    if re.search(r"\d{5,}:[A-Za-z0-9_-]{30,}", encoded):
        raise ServiceValidationError("Remove bot credentials from the rendered parameters")
    frozen = json.loads(encoded)
    await queue.enqueue(
        call.service,
        [
            {
                **frozen,
                "config_entry_id": entry_id,
                "chat_id": [chat] if call.service == SEND else chat,
            }
            for entry_id, chat in targets(call)
        ],
        policy,
    )


async def manage(call: ServiceCall) -> None:
    await active_queue(call.hass).manage(call.service)


@callback
def register_services(hass: HomeAssistant) -> None:
    hass.services.async_register(DOMAIN, SEND, handle_action, schema=SEND_SCHEMA)
    hass.services.async_register(DOMAIN, EDIT, handle_action, schema=EDIT_SCHEMA)
    for action in ("retry_pending", "retry_failed", "clear_failed"):
        async_register_admin_service(hass, DOMAIN, action, manage)
