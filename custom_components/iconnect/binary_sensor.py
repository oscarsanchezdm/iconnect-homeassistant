"""Binary sensors for Domusa iConnect."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .alarm_codes import alarm_extra_attributes, normalize_alarm_code
from .const import CONF_BOILER_MODEL, DOMAIN
from .coordinator import IConnectCoordinator
from .device_info import iconnect_device_info


@dataclass(frozen=True, kw_only=True)
class IConnectBinaryDescription(BinarySensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], bool]
    alarm_attrs: bool = False


def _on(val: Any) -> bool:
    return val in (True, 1, "1", "true")


BINARY_SENSORS: tuple[IConnectBinaryDescription, ...] = (
    IConnectBinaryDescription(
        key="demandaquemador",
        translation_key="burner",
        device_class=BinarySensorDeviceClass.RUNNING,
        value_fn=lambda d: _on(d.get("demandaquemador")),
    ),
    IConnectBinaryDescription(
        key="calderaon",
        translation_key="boiler_on",
        device_class=BinarySensorDeviceClass.POWER,
        value_fn=lambda d: _on(d.get("calderaon")),
    ),
    IConnectBinaryDescription(
        key="demandaacs",
        translation_key="acs_demand",
        value_fn=lambda d: _on(d.get("demandaacs")),
    ),
    IConnectBinaryDescription(
        key="demandacalefaccioncd",
        translation_key="heating_demand",
        value_fn=lambda d: _on(d.get("demandacalefaccioncd")),
    ),
    IConnectBinaryDescription(
        key="antihielo",
        translation_key="frost_protection",
        device_class=BinarySensorDeviceClass.COLD,
        value_fn=lambda d: _on(d.get("antihielo")),
    ),
    IConnectBinaryDescription(
        key="has_error",
        translation_key="alarm",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=lambda d: normalize_alarm_code(d.get("error")) is not None,
        alarm_attrs=True,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: IConnectCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        IConnectBinarySensor(coordinator, desc) for desc in BINARY_SENSORS
    )


class IConnectBinarySensor(
    CoordinatorEntity[IConnectCoordinator], BinarySensorEntity
):
    _attr_has_entity_name = True

    def __init__(
        self, coordinator: IConnectCoordinator, description: IConnectBinaryDescription
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.boiler_id}_{description.key}"
        self._attr_device_info = iconnect_device_info(coordinator)

    @property
    def is_on(self) -> bool:
        desc: IConnectBinaryDescription = self.entity_description  # type: ignore[assignment]
        estado = self.coordinator.data.get("estado") or {}
        return desc.value_fn(estado)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        desc: IConnectBinaryDescription = self.entity_description  # type: ignore[assignment]
        if not desc.alarm_attrs:
            return None
        model = self.coordinator.entry.data.get(CONF_BOILER_MODEL)
        estado = self.coordinator.data.get("estado") or {}
        return alarm_extra_attributes(model, estado.get("error"))
