"""Immutable delivery records. Payloads contain only rendered JSON values."""

from dataclasses import dataclass, field
from typing import Any

type Key = tuple[str, int, int | None]


@dataclass(frozen=True)
class Policy:
    max_attempts: int
    initial_delay: int
    max_delay: int
    multiplier: float


@dataclass(frozen=True)
class Item:
    id: str
    operation: str
    payload: dict[str, Any] = field(repr=False)
    policy: Policy
    created: float
    due: float
    attempts: int = 0
    last_attempt: float | None = None
    error: str | None = None
    status: str = "pending"

    @property
    def key(self) -> Key:
        chat = self.payload["chat_id"]
        return (
            self.payload["config_entry_id"],
            chat[0] if isinstance(chat, list) else chat,
            self.payload.get("message_id"),
        )


@dataclass(frozen=True)
class State:
    pending: tuple[Item, ...] = ()
    failed: tuple[Item, ...] = ()
    sent: int = 0
    retries: int = 0
    last_success: float | None = None
    last_error: str | None = None
    cooldowns: dict[str, float] = field(default_factory=dict)
