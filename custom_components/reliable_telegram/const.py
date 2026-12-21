"""Configuration shared by the UI and action schemas."""

import math

import probatio as p

DOMAIN = "reliable_telegram"
NAME = "Reliable Telegram"
BOT = "telegram_bot"
SEND = "send_message"
EDIT = "edit_message"

DEFAULTS = {
    "send_max_attempts": 0,
    "edit_max_attempts": 3,
    "initial_delay": 5,
    "max_delay": 300,
    "multiplier": 2.0,
    "capacity": 1000,
    "failed_limit": 100,
    "coalesce_edits": True,
    "diagnostic_logging": False,
}


def whole_number(value: object) -> int:
    """Never round a target or turn a fractional budget into unlimited retries."""
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float, str))
        or (isinstance(value, float) and not value.is_integer())
    ):
        raise p.Invalid("Expected a whole number")
    try:
        return int(value)
    except ValueError:
        raise p.Invalid("Expected a whole number") from None


def finite(value: float) -> float:
    if not math.isfinite(value):
        raise p.Invalid("Expected a finite value")
    return value


def integer(low: int, high: int) -> p.All:
    """Validate whole numbers from action YAML or UI fields."""
    return p.All(whole_number, p.Range(min=low, max=high))


POLICY_FIELDS = {
    "max_attempts": integer(0, 1_000_000),
    "initial_delay": integer(1, 86400),
    "max_delay": integer(1, 86400),
    "multiplier": p.All(p.Coerce(float), finite, p.Range(min=1, max=100)),
}
