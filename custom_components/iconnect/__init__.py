"""Domusa iConnect Home Assistant integration."""

from __future__ import annotations

import logging

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import IConnectApi
from .const import CONF_BOILER_ID, CONF_SCHEDULE_ACS_ID, CONF_SCHEDULE_HEAT_ID, DOMAIN
from .coordinator import IConnectCoordinator, get_scan_interval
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


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up iConnect from a config entry."""
    session = async_get_clientsession(hass)
    api = IConnectApi(
        session,
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        access_token=entry.data.get("access_token"),
        refresh_token=entry.data.get("refresh_token"),
    )
    boiler_id = entry.data[CONF_BOILER_ID]
    alias = entry.data.get("alias") or boiler_id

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
        schedule_sync = None  # type: ignore[assignment]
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
    )
    await coordinator.async_config_entry_first_refresh()

    if api.access_token != entry.data.get("access_token") or api.refresh_token != entry.data.get(
        "refresh_token"
    ):
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                "access_token": api.access_token,
                "refresh_token": api.refresh_token,
            },
        )

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Device exists after platforms load — attach Schedule helpers to it.
    if schedule_sync is not None:
        schedule_sync.async_attach_to_boiler_device()
        entry.async_on_unload(schedule_sync.async_unload)

    async def _pull_schedules(call: ServiceCall) -> None:
        for coord in hass.data.get(DOMAIN, {}).values():
            if not isinstance(coord, IConnectCoordinator) or not coord.schedule_sync:
                continue
            caldera = (coord.data or {}).get("config_caldera") or {}
            await coord.schedule_sync.async_force_pull(caldera)

    async def _push_schedules(call: ServiceCall) -> None:
        for coord in hass.data.get(DOMAIN, {}).values():
            if not isinstance(coord, IConnectCoordinator) or not coord.schedule_sync:
                continue
            caldera = (coord.data or {}).get("config_caldera") or {}
            await coord.schedule_sync.async_force_push(caldera)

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
