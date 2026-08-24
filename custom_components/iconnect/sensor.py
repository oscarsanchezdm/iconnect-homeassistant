"""Sensors for Domusa iConnect."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfMass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .alarm_codes import alarm_extra_attributes, lookup_alarm
from .const import CONF_BOILER_MODEL, DOMAIN
from .coordinator import IConnectCoordinator
from .device_info import iconnect_device_info


@dataclass(frozen=True, kw_only=True)
class IConnectSensorDescription(SensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], Any]
    source: str = "estado"
    alarm_field: str | None = None


SENSORS: tuple[IConnectSensorDescription, ...] = (
    IConnectSensorDescription(
        key="tempsondaexterior",
        translation_key="outdoor_temperature",
        name="Temperatura exterior",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda d: _num(d.get("tempsondaexterior")),
    ),
    IConnectSensorDescription(
        key="temprealcd",
        name="Temperatura caldera",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda d: _num(d.get("temprealcd")),
    ),
    IConnectSensorDescription(
        key="presionagua",
        name="Pressió aigua",
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPressure.BAR,
        suggested_display_precision=2,
        value_fn=lambda d: _num(d.get("presionagua")),
    ),
    IConnectSensorDescription(
        key="contadorkgpelletsconsumido",
        name="Pellets consumits",
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        value_fn=lambda d: _num(d.get("contadorkgpelletsconsumido")),
    ),
    IConnectSensorDescription(
        key="error",
        name="Codi error",
        value_fn=lambda d: d.get("error"),
        alarm_field="error",
    ),
    IConnectSensorDescription(
        key="warning",
        name="Codi warning",
        value_fn=lambda d: d.get("warning"),
        alarm_field="warning",
    ),
    IConnectSensorDescription(
        key="estadocontrol",
        name="Estat control",
        value_fn=lambda d: d.get("estadocontrol"),
    ),
    IConnectSensorDescription(
        key="e_pob",
        name="Nivell cenicero",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: _num(d.get("e_pob")),
    ),
    IConnectSensorDescription(
        key="contquemador",
        name="Hores cremador",
        state_class=SensorStateClass.TOTAL_INCREASING,
        source="contadores",
        value_fn=lambda d: _num(d.get("contquemador")),
    ),
    IConnectSensorDescription(
        key="contkilos",
        name="kg pellets (comptador)",
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        source="contadores",
        value_fn=lambda d: _num(d.get("contkilos")),
    ),
)


def _num(val: Any) -> float | None:
    try:
        if val is None:
            return None
        return float(val)
    except (TypeError, ValueError):
        return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: IConnectCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(IConnectSensor(coordinator, desc) for desc in SENSORS)


class IConnectSensor(CoordinatorEntity[IConnectCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(
        self, coordinator: IConnectCoordinator, description: IConnectSensorDescription
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.boiler_id}_{description.key}"
        self._attr_device_info = iconnect_device_info(coordinator)

    @property
    def _boiler_model(self) -> str | None:
        return self.coordinator.entry.data.get(CONF_BOILER_MODEL)

    @property
    def native_value(self) -> Any:
        desc: IConnectSensorDescription = self.entity_description  # type: ignore[assignment]
        data = self.coordinator.data.get(desc.source) or {}
        raw = desc.value_fn(data)
        if desc.alarm_field:
            info = lookup_alarm(self._boiler_model, raw)
            if info is None:
                return None
            return info["display"]
        return raw

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        desc: IConnectSensorDescription = self.entity_description  # type: ignore[assignment]
        if not desc.alarm_field:
            return None
        estado = self.coordinator.data.get("estado") or {}
        return alarm_extra_attributes(
            self._boiler_model, estado.get(desc.alarm_field)
        )
