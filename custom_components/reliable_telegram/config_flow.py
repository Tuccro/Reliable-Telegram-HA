"""One shared queue for all configured bots."""

import math
from typing import Any

import probatio as p
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import NumberSelector, NumberSelectorConfig, NumberSelectorMode

from .const import DEFAULTS, DOMAIN, NAME


class ReliableTelegramFlow(ConfigFlow, domain=DOMAIN):
    """Install the queue without asking for a second set of credentials."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if user_input is not None:
            return self.async_create_entry(title=NAME, data={})
        return self.async_show_form(step_id="user", data_schema=p.Schema({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return QueueOptions()


def number(low: int, high: int, step: float = 1) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(min=low, max=high, step=step, mode=NumberSelectorMode.BOX)
    )


class QueueOptions(OptionsFlow):
    """The running queue reads new entry options at admission."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            if not math.isfinite(user_input["multiplier"]):
                errors["multiplier"] = "invalid_multiplier"
            elif user_input["initial_delay"] > user_input["max_delay"]:
                errors["max_delay"] = "delay_order"
            elif any(not float(v).is_integer() for k, v in user_input.items() if k != "multiplier"):
                errors["base"] = "whole_numbers"
            else:
                return self.async_create_entry(
                    data={k: type(DEFAULTS[k])(v) for k, v in user_input.items()}
                )

        fields = {
            "send_max_attempts": number(0, 1_000_000),
            "edit_max_attempts": number(0, 1_000_000),
            "initial_delay": number(1, 86400),
            "max_delay": number(1, 86400),
            "multiplier": number(1, 100, 0.1),
            "capacity": number(1, 10000),
            "failed_limit": number(1, 10000),
            "coalesce_edits": bool,
            "diagnostic_logging": bool,
        }
        options = {**DEFAULTS, **self.config_entry.options, **(user_input or {})}
        return self.async_show_form(
            step_id="init",
            errors=errors,
            data_schema=p.Schema(
                {
                    p.Required(key, default=options[key]): validator
                    for key, validator in fields.items()
                }
            ),
        )
