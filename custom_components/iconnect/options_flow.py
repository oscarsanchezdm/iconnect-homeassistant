"""Options flow for Domusa iConnect."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback

from .alarm_codes import BOILER_MODELS, MODEL_NONE
from .const import (
    CONF_BOILER_MODEL,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
)


@callback
def get_options_schema(current_interval: int, current_model: str) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_SCAN_INTERVAL,
                default=current_interval,
            ): vol.All(
                vol.Coerce(int),
                vol.Range(min=60, max=3600),
            ),
            vol.Required(
                CONF_BOILER_MODEL,
                default=current_model,
            ): vol.In(BOILER_MODELS),
        }
    )


class IConnectOptionsFlowHandler(config_entries.OptionsFlow):
    """Handle scan interval and boiler model options."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        current_interval = int(
            self._entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )
        current_model = self._entry.data.get(CONF_BOILER_MODEL, MODEL_NONE)
        if user_input is not None:
            model = user_input.pop(CONF_BOILER_MODEL, current_model)
            model_changed = model != self._entry.data.get(CONF_BOILER_MODEL)
            if model_changed:
                self.hass.config_entries.async_update_entry(
                    self._entry,
                    data={**self._entry.data, CONF_BOILER_MODEL: model},
                )
            result = self.async_create_entry(title="", data=user_input)
            if model_changed:
                self.hass.async_create_task(
                    self.hass.config_entries.async_reload(self._entry.entry_id)
                )
            return result

        return self.async_show_form(
            step_id="init",
            data_schema=get_options_schema(current_interval, current_model),
        )
