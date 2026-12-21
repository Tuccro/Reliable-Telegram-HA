"""Retry decisions for Core, Telegram and transport exceptions."""

from datetime import timedelta
from unittest.mock import patch

import httpx
import pytest
from custom_components.reliable_telegram.models import Policy
from custom_components.reliable_telegram.retry import classify, delay
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from telegram.error import Forbidden, InvalidToken, RetryAfter, TimedOut


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (httpx.ConnectError("connect"), "transient"),
        (httpx.ConnectTimeout("connect"), "transient"),
        (httpx.ReadTimeout("read"), "ambiguous"),
        (ConnectionResetError(), "ambiguous"),
        (TimedOut(), "ambiguous"),
        (Forbidden("denied"), "permanent"),
        (InvalidToken(), "permanent"),
        (
            ServiceValidationError(
                translation_domain="telegram_bot", translation_key="entry_not_loaded"
            ),
            "unavailable",
        ),
        (HomeAssistantError("opaque"), "ambiguous"),
        (HomeAssistantError("httpx.ConnectError"), "transient"),
        (HomeAssistantError("Message is not modified"), "ambiguous"),
    ],
)
def test_causes(exc, reason):
    error = HomeAssistantError("action failed")
    error.__cause__ = exc
    assert classify(error, edit=False).reason == reason


@pytest.mark.parametrize(
    ("status", "outcome"), [(429, "rate_limited"), (503, "transient"), (403, "permanent")]
)
def test_http(status, outcome):
    headers = {"Retry-After": "90"} if status == 429 else {}
    response = httpx.Response(
        status, headers=headers, request=httpx.Request("POST", "https://example.org")
    )
    with pytest.raises(httpx.HTTPStatusError) as exc:
        response.raise_for_status()
    result = classify(exc.value, edit=False)
    assert result.reason == outcome
    assert result.retry_after == (90 if status == 429 else 0)


def test_backoff():
    policy = Policy(0, 5, 300, 2.0)
    with patch("random.uniform", return_value=1):
        assert [delay(policy, n) for n in (1, 2, 3, 7, 100000)] == [5, 10, 20, 300, 300]
    assert 4.5 <= delay(policy, 1) <= 5.5
    assert 270 <= delay(policy, 1000) <= 300
    assert classify(RetryAfter(timedelta(seconds=45)), edit=False).retry_after == 45
