"""Number entities (heating flow setpoint)."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import IConnectApiError
from .const import (
    DOMAIN,
    FLOW_SETPOINT_MAX,
    FLOW_SETPOINT_MIN,
    FLOW_SETPOINT_STEP,
)
from .coordinator import IConnectCoordinator
from .device_info import iconnect_device_info
from .util import parse_flow_value, api_error, round_flow_setpoint


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: IConnectCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([IConnectHeatingFlowSetpoint(coordinator)])


class IConnectHeatingFlowSetpoint(
    CoordinatorEntity[IConnectCoordinator], NumberEntity
):
    """Shared boiler flow impuls (tempconsignacd), 40–75 °C step 5 — same as ACS target."""

    _attr_has_entity_name = True
    _attr_translation_key = "heating_flow_setpoint"
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = FLOW_SETPOINT_MIN
    _attr_native_max_value = FLOW_SETPOINT_MAX
    _attr_native_step = FLOW_SETPOINT_STEP
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: IConnectCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.boiler_id}_tempconsignacd"
        self._attr_device_info = iconnect_device_info(coordinator)

    @property
    def native_value(self) -> float | None:
        return parse_flow_value(
            (self.coordinator.data.get("estado") or {}).get("tempconsignacd")
        )

    async def async_set_native_value(self, value: float) -> None:
        target = round_flow_setpoint(value)
        try:
            async with self.coordinator.async_write_cycle():
                await self.coordinator.api.async_set_estado(
                    self.coordinator.boiler_id,
                    {"tempconsignacd": target},
                )
        except IConnectApiError as err:
            raise api_error(err) from err
