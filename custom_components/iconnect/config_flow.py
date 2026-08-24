"""Config flow for Domusa iConnect."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .alarm_codes import BOILER_MODELS, MODEL_BIOCLASS_IC_DX
from .api import IConnectApi, IConnectApiError, IConnectAuthError
from .const import CONF_BOILER_ID, CONF_BOILER_MODEL, DOMAIN

_LOGGER = logging.getLogger(__name__)

STEP_USER = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


class IConnectConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for iConnect."""

    VERSION = 1

    @staticmethod
    @config_entries.callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        from .options_flow import IConnectOptionsFlowHandler

        return IConnectOptionsFlowHandler(config_entry)

    def __init__(self) -> None:
        self._username: str | None = None
        self._password: str | None = None
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._boilers: list[dict[str, Any]] = []
        self._boiler: dict[str, Any] | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            session = async_get_clientsession(self.hass)
            api = IConnectApi(
                session,
                user_input[CONF_USERNAME],
                user_input[CONF_PASSWORD],
            )
            try:
                await api.async_login()
                boilers = await api.async_list_boilers()
            except IConnectAuthError:
                errors["base"] = "invalid_auth"
            except (IConnectApiError, aiohttp.ClientError) as err:
                _LOGGER.error("Cannot connect: %s", err)
                errors["base"] = "cannot_connect"
            else:
                if not boilers:
                    errors["base"] = "no_boilers"
                else:
                    self._username = user_input[CONF_USERNAME]
                    self._password = user_input[CONF_PASSWORD]
                    self._access_token = api.access_token
                    self._refresh_token = api.refresh_token
                    self._boilers = boilers
                    if len(boilers) == 1:
                        self._boiler = boilers[0]
                        return await self.async_step_model()
                    return await self.async_step_boiler()

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER,
            errors=errors,
        )

    async def async_step_boiler(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        options = {
            b.get("idcaldera", ""): (b.get("alias") or b.get("idcaldera") or "?")
            for b in self._boilers
            if b.get("idcaldera")
        }
        schema = vol.Schema({vol.Required(CONF_BOILER_ID): vol.In(options)})
        if user_input is not None:
            self._boiler = next(
                b
                for b in self._boilers
                if b.get("idcaldera") == user_input[CONF_BOILER_ID]
            )
            return await self.async_step_model()

        return self.async_show_form(step_id="boiler", data_schema=schema)

    async def async_step_model(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        schema = vol.Schema(
            {
                vol.Required(CONF_BOILER_MODEL, default=MODEL_BIOCLASS_IC_DX): vol.In(
                    BOILER_MODELS
                ),
            }
        )
        if user_input is not None:
            assert self._boiler is not None
            return await self._async_create(
                self._boiler, user_input[CONF_BOILER_MODEL]
            )

        return self.async_show_form(
            step_id="model",
            data_schema=schema,
            description_placeholders={
                "hint": (
                    "BioClass iC DX afegeix títol i descripció dels codis E-xx "
                    "(manual / app). Cap = només el número cru."
                ),
            },
        )

    async def _async_create(
        self, boiler: dict[str, Any], boiler_model: str
    ) -> config_entries.ConfigFlowResult:
        boiler_id = str(boiler["idcaldera"])
        await self.async_set_unique_id(boiler_id)
        self._abort_if_unique_id_configured()
        alias = boiler.get("alias") or boiler_id
        alias_zonas = boiler.get("aliasZonas") or []
        return self.async_create_entry(
            title=f"iConnect {alias}",
            data={
                CONF_USERNAME: self._username,
                CONF_PASSWORD: self._password,
                CONF_BOILER_ID: boiler_id,
                CONF_BOILER_MODEL: boiler_model,
                "alias": alias,
                "alias_zonas": alias_zonas,
                "access_token": self._access_token,
                "refresh_token": self._refresh_token,
            },
        )
