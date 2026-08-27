"""Operating mode select (off / winter / summer / heating only)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import IConnectApiError
from .const import DOMAIN, MODOFUNCCALDERA_OPTIONS
from .coordinator import IConnectCoordinator
from .device_info import iconnect_device_info
from .util import api_error

_REVERSE = {v: k for k, v in MODOFUNCCALDERA_OPTIONS.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: IConnectCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([IConnectModeSelect(coordinator)])


class IConnectModeSelect(CoordinatorEntity[IConnectCoordinator], SelectEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "mode_funcionament"
    _attr_options = list(MODOFUNCCALDERA_OPTIONS.values())

    def __init__(self, coordinator: IConnectCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.boiler_id}_modofunc"
        self._attr_device_info = iconnect_device_info(coordinator)

    @property
    def current_option(self) -> str | None:
        modo = (self.coordinator.data.get("estado") or {}).get("modofunccaldera")
        try:
            return MODOFUNCCALDERA_OPTIONS.get(int(modo))
        except (TypeError, ValueError):
            return None

    async def async_select_option(self, option: str) -> None:
        if option not in _REVERSE:
            return
        try:
            async with self.coordinator.async_write_cycle():
                await self.coordinator.api.async_set_operating_mode(
                    self.coordinator.boiler_id, _REVERSE[option]
                )
        except IConnectApiError as err:
            raise api_error(err) from err
