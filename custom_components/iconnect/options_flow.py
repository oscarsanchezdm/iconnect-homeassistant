"""Options flow for Domusa iConnect."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback

from .alarm_codes import BOILER_MODELS, MODEL_NONE
from .const import (
    CONF_BOILER_MODEL,
    CONF_CONNECTION,
    CONF_MQTT_PREFIX,
    CONF_SCAN_INTERVAL,
    CONNECTION_CLOUD,
    CONNECTION_LOCAL_MQTT,
    DEFAULT_LOCAL_SCAN_INTERVAL,
    DEFAULT_MQTT_PREFIX,
    DEFAULT_SCAN_INTERVAL,
)


@callback
def get_options_schema(
    current_interval: int,
    current_model: str,
    current_connection: str,
    current_prefix: str,
) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_CONNECTION,
                default=current_connection,
            ): vol.In(
                {
                    CONNECTION_LOCAL_MQTT: "Local MQTT",
                    CONNECTION_CLOUD: "iConnect cloud",
                }
            ),
            vol.Required(
                CONF_MQTT_PREFIX,
                default=current_prefix,
            ): str,
            vol.Required(
                CONF_SCAN_INTERVAL,
                default=current_interval,
            ): vol.All(
                vol.Coerce(int),
                vol.Range(min=15, max=3600),
            ),
            vol.Required(
                CONF_BOILER_MODEL,
                default=current_model,
            ): vol.In(BOILER_MODELS),
        }
    )


class IConnectOptionsFlowHandler(config_entries.OptionsFlow):
    """Handle connection mode, scan interval and boiler model options."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        current_connection = self._entry.data.get(
            CONF_CONNECTION, CONNECTION_CLOUD
        )
        default_interval = (
            DEFAULT_LOCAL_SCAN_INTERVAL
            if current_connection == CONNECTION_LOCAL_MQTT
            else DEFAULT_SCAN_INTERVAL
        )
        current_interval = int(
            self._entry.options.get(CONF_SCAN_INTERVAL, default_interval)
        )
        current_model = self._entry.data.get(CONF_BOILER_MODEL, MODEL_NONE)
        current_prefix = self._entry.data.get(
            CONF_MQTT_PREFIX, DEFAULT_MQTT_PREFIX
        )
        if user_input is not None:
            model = user_input.pop(CONF_BOILER_MODEL, current_model)
            connection = user_input.pop(CONF_CONNECTION, current_connection)
            prefix = (user_input.pop(CONF_MQTT_PREFIX, current_prefix) or "").strip()
            data_changed = (
                model != self._entry.data.get(CONF_BOILER_MODEL)
                or connection != self._entry.data.get(CONF_CONNECTION, CONNECTION_CLOUD)
                or prefix
                != self._entry.data.get(CONF_MQTT_PREFIX, DEFAULT_MQTT_PREFIX)
            )
            if data_changed:
                new_data = {
                    **self._entry.data,
                    CONF_BOILER_MODEL: model,
                    CONF_CONNECTION: connection,
                    CONF_MQTT_PREFIX: prefix or DEFAULT_MQTT_PREFIX,
                }
                self.hass.config_entries.async_update_entry(
                    self._entry, data=new_data
                )
            result = self.async_create_entry(title="", data=user_input)
            if data_changed:
                self.hass.async_create_task(
                    self.hass.config_entries.async_reload(self._entry.entry_id)
                )
            return result

        return self.async_show_form(
            step_id="init",
            data_schema=get_options_schema(
                current_interval,
                current_model,
                current_connection,
                current_prefix,
            ),
        )
