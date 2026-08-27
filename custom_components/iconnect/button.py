"""Button entities for Domusa iConnect."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import IConnectApiError
from .const import DOMAIN
from .coordinator import IConnectCoordinator
from .device_info import iconnect_device_info
from .util import api_error


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: IConnectCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([IConnectResetPelletsButton(coordinator)])


class IConnectResetPelletsButton(
    CoordinatorEntity[IConnectCoordinator], ButtonEntity
):
    """Reset the resettable fuel consumption counter (contkilos), as in the app."""

    _attr_has_entity_name = True
    _attr_translation_key = "reset_pellets_consumed"

    def __init__(self, coordinator: IConnectCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.boiler_id}_reset_contkilos"
        self._attr_device_info = iconnect_device_info(coordinator)

    async def async_press(self) -> None:
        try:
            async with self.coordinator.async_write_cycle(refresh_aux=True):
                await self.coordinator.api.async_reset_contadores(
                    self.coordinator.boiler_id, {"contkilos": 0}
                )
        except IConnectApiError as err:
            raise api_error(err) from err
