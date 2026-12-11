"""Domusa iConnect Home Assistant integration."""

from __future__ import annotations

import asyncio
import logging

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import IConnectApi, IConnectApiError
from .const import (
    CONF_BOILER_ID,
    CONF_CONNECTION,
    CONF_MQTT_PREFIX,
    CONF_SCHEDULE_ACS_ID,
    CONF_SCHEDULE_HEAT_ID,
    CONNECTION_CLOUD,
    CONNECTION_LOCAL_MQTT,
    DEFAULT_MQTT_PREFIX,
    DOMAIN,
)
from .coordinator import IConnectCoordinator, get_scan_interval
from .mqtt_api import IConnectMqttApi
from .schedule_sync import IConnectScheduleSync


_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.CLIMATE,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SELECT,
    Platform.BUTTON,
]

SERVICE_PULL_SCHEDULES = "pull_schedules"
SERVICE_PUSH_SCHEDULES = "push_schedules"


def connection_mode(entry: ConfigEntry) -> str:
    return entry.data.get(CONF_CONNECTION, CONNECTION_CLOUD)


async def _async_for_schedule_sync(hass: HomeAssistant, action: str) -> None:
    for coord in hass.data.get(DOMAIN, {}).values():
        if not isinstance(coord, IConnectCoordinator) or not coord.schedule_sync:
            continue
        caldera = (coord.data or {}).get("config_caldera") or {}
        sync = coord.schedule_sync
        if action == "pull":
            await sync.async_force_pull(caldera)
        else:
            await sync.async_force_push(caldera)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up iConnect from a config entry."""
    mode = connection_mode(entry)
    boiler_id = entry.data[CONF_BOILER_ID]
    alias = entry.data.get("alias") or boiler_id

    schedule_sync = None
    if mode == CONNECTION_LOCAL_MQTT:
        _LOGGER.info(
            "iConnect mode local MQTT (prefix=%s)",
            entry.data.get(CONF_MQTT_PREFIX, DEFAULT_MQTT_PREFIX),
        )
        api: IConnectApi | IConnectMqttApi = IConnectMqttApi(
            hass,
            topic_prefix=entry.data.get(CONF_MQTT_PREFIX, DEFAULT_MQTT_PREFIX),
        )
        try:
            await api.async_start()
        except (IConnectApiError, TimeoutError, asyncio.TimeoutError) as err:
            raise ConfigEntryNotReady(str(err)) from err
        entry.async_on_unload(api.async_stop)
    else:
        session = async_get_clientsession(hass)
        api = IConnectApi(
            session,
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
            access_token=entry.data.get("access_token"),
            refresh_token=entry.data.get("refresh_token"),
        )
        schedule_sync = IConnectScheduleSync(
            hass,
            api,
            boiler_id,
            alias,
            acs_schedule_id=entry.data.get(CONF_SCHEDULE_ACS_ID),
            heat_schedule_id=entry.data.get(CONF_SCHEDULE_HEAT_ID),
        )
        try:
            schedule_ids = await schedule_sync.async_setup()
        except Exception:  # noqa: BLE001
            _LOGGER.exception(
                "Could not create/link Schedule helpers — "
                "schedules sync disabled until next reload"
            )
            schedule_ids = {}
            schedule_sync = None
        else:
            if (
                schedule_ids.get(CONF_SCHEDULE_ACS_ID)
                != entry.data.get(CONF_SCHEDULE_ACS_ID)
                or schedule_ids.get(CONF_SCHEDULE_HEAT_ID)
                != entry.data.get(CONF_SCHEDULE_HEAT_ID)
            ):
                hass.config_entries.async_update_entry(
                    entry, data={**entry.data, **schedule_ids}
                )

    coordinator = IConnectCoordinator(
        hass,
        entry,
        api,
        boiler_id,
        alias=alias,
        schedule_sync=schedule_sync,
        local_mqtt=mode == CONNECTION_LOCAL_MQTT,
    )
    if mode == CONNECTION_LOCAL_MQTT and isinstance(api, IConnectMqttApi):
        api.set_on_update(coordinator.async_mqtt_push)
        # Allow retained MQTT messages to populate the cache before first poll.
        await asyncio.sleep(0.5)

    await coordinator.async_config_entry_first_refresh()
    if mode != CONNECTION_LOCAL_MQTT:
        coordinator._persist_tokens()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if schedule_sync is not None:
        schedule_sync.async_attach_to_boiler_device()
        entry.async_on_unload(schedule_sync.async_unload)

    async def _pull_schedules(_call: ServiceCall) -> None:
        await _async_for_schedule_sync(hass, "pull")

    async def _push_schedules(_call: ServiceCall) -> None:
        await _async_for_schedule_sync(hass, "push")

    if not hass.services.has_service(DOMAIN, SERVICE_PULL_SCHEDULES):
        hass.services.async_register(
            DOMAIN,
            SERVICE_PULL_SCHEDULES,
            _pull_schedules,
            schema=vol.Schema({}),
        )
        hass.services.async_register(
            DOMAIN,
            SERVICE_PUSH_SCHEDULES,
            _push_schedules,
            schema=vol.Schema({}),
        )

    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    coordinator: IConnectCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.set_update_interval(get_scan_interval(entry))


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        if not hass.data.get(DOMAIN):
            hass.services.async_remove(DOMAIN, SERVICE_PULL_SCHEDULES)
            hass.services.async_remove(DOMAIN, SERVICE_PUSH_SCHEDULES)
    return unload_ok
