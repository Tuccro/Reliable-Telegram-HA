"""Sanitized failure classification without importing an optional bot library."""

import math
import random
import re
from dataclasses import dataclass
from datetime import timedelta

import probatio as p
from homeassistant.exceptions import ServiceNotFound, ServiceValidationError

from .models import Policy


@dataclass(frozen=True)
class Failure:
    reason: str
    retry_after: float = 0

    @property
    def permanent(self) -> bool:
        return self.reason == "permanent"


def delay(policy: Policy, attempts: int) -> float:
    """Jitter by up to 10%, even after the exponential reaches the cap."""
    try:
        base = min(policy.max_delay, policy.initial_delay * policy.multiplier ** (attempts - 1))
    except OverflowError:
        base = policy.max_delay
    return max(1, min(policy.max_delay, base * random.uniform(0.9, 1.1)))


def seconds(value: object) -> float:
    if isinstance(value, timedelta):
        value = value.total_seconds()
    try:
        number = float(value)
    except ValueError, TypeError, OverflowError:
        return 0
    return number if math.isfinite(number) and number > 0 else 0


def classify(exc: Exception, *, edit: bool) -> Failure | None:
    """Prefer structured information. Never return exception text to callers."""
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__ or current.__context__
    names = {type(e).__name__ for e in chain}
    if any(
        isinstance(e, ServiceNotFound) or getattr(e, "translation_key", None) == "entry_not_loaded"
        for e in chain
    ):
        return Failure("unavailable")
    for error in chain:
        response = getattr(error, "response", None)
        status = (
            getattr(response, "status_code", None)
            or getattr(error, "status_code", None)
            or getattr(error, "status", None)
        )
        retry = seconds(getattr(error, "retry_after", None)) or seconds(
            getattr(response, "headers", {}).get("Retry-After")
        )
        if retry or status == 429 or type(error).__name__ == "RetryAfter":
            return Failure("rate_limited", retry)
        if isinstance(status, int):
            if status >= 500:
                return Failure("transient")
            if status == 408:
                return Failure("ambiguous")
            if 400 <= status < 500:
                if edit and "message is not modified" in str(error).lower():
                    return None
                return Failure("permanent")

    text = " ".join(str(e).lower() for e in chain)
    if edit and "message is not modified" in text:
        return None
    if names & {
        "BadRequest",
        "Forbidden",
        "InvalidToken",
        "ChatMigrated",
        "EndPointNotFound",
        "UnknownEntry",
    } or any(
        isinstance(e, (ServiceValidationError, p.Invalid, ValueError, TypeError)) for e in chain
    ):
        return Failure("permanent")
    if names & {
        "ReadTimeout",
        "ReadError",
        "WriteTimeout",
        "WriteError",
        "RemoteProtocolError",
        "ConnectionResetError",
        "BrokenPipeError",
    }:
        return Failure("ambiguous")
    if names & {
        "ConnectionError",
        "ConnectError",
        "ConnectTimeout",
        "PoolTimeout",
        "gaierror",
        "ConnectionRefusedError",
        "ClientConnectorError",
    }:
        return Failure("transient")
    if match := re.search(r"retry[ _]after[: =]+(\d+(?:\.\d+)?)", text):
        return Failure("rate_limited", seconds(match[1]))
    if "too many requests" in text or re.search(r"\b(?:http|status(?: code)?)[: ]+429\b", text):
        return Failure("rate_limited")
    if any(
        key in text
        for key in (
            "chat not found",
            "bot was blocked",
            "message can't be edited",
            "message to edit not found",
            "not enough rights",
            "invalid token",
            "can't parse entities",
        )
    ):
        return Failure("permanent")
    if re.search(r"\b(?:http|status(?: code)?)[: ]+5\d\d\b", text):
        return Failure("transient")
    if any(
        key in text
        for key in (
            "connecterror",
            "connecttimeout",
            "network is unreachable",
            "bad gateway",
            "service unavailable",
        )
    ):
        return Failure("transient")
    return Failure("ambiguous")
