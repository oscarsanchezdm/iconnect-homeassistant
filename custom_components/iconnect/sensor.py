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
    value_fn: Callable[[dict[str, Any]], Any] | None = None
    source: str = "estado"
    alarm_field: str | None = None
    # Special computed sensors (need more than one payload).
    computed: str | None = None


SENSORS: tuple[IConnectSensorDescription, ...] = (
    IConnectSensorDescription(
        key="tempsondaexterior",
        translation_key="outdoor_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda d: _num(d.get("tempsondaexterior")),
    ),
    IConnectSensorDescription(
        key="temprealacs",
        translation_key="acs_water_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda d: _num(d.get("temprealacs")),
    ),
    IConnectSensorDescription(
        key="temprealcd",
        translation_key="boiler_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value_fn=lambda d: _num(d.get("temprealcd")),
    ),
    IConnectSensorDescription(
        key="presionagua",
        translation_key="water_pressure",
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPressure.BAR,
        suggested_display_precision=2,
        value_fn=lambda d: _num(d.get("presionagua")),
    ),
    IConnectSensorDescription(
        key="contkilos",
        translation_key="pellets_consumed",
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        source="contadores",
        value_fn=lambda d: _num(d.get("contkilos")),
    ),
    IConnectSensorDescription(
        key="ash_pan_level",
        translation_key="ash_pan_level",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        computed="ash_pan",
    ),
    IConnectSensorDescription(
        key="error",
        translation_key="error_code",
        value_fn=lambda d: d.get("error"),
        alarm_field="error",
    ),
    IConnectSensorDescription(
        key="warning",
        translation_key="warning_code",
        value_fn=lambda d: d.get("warning"),
        alarm_field="warning",
    ),
    IConnectSensorDescription(
        key="estadocontrol",
        translation_key="control_state",
        value_fn=lambda d: d.get("estadocontrol"),
    ),
    IConnectSensorDescription(
        key="contquemador",
        translation_key="burner_hours",
        state_class=SensorStateClass.TOTAL_INCREASING,
        source="contadores",
        value_fn=lambda d: _num(d.get("contquemador")),
    ),
)


def _num(val: Any) -> float | None:
    try:
        if val is None:
            return None
        return float(val)
    except (TypeError, ValueError):
        return None


def _ash_pan_percent(estado: dict[str, Any], config: dict[str, Any]) -> float | None:
    """Same formula as the iConnect app (infoCenicero)."""
    consumed = _num(estado.get("contadorkgpelletsconsumido"))
    threshold = _num(config.get("e_ceni"))
    if consumed is None or threshold is None:
        return None
    if threshold in (0, 65535) or consumed == 0:
        return None
    return round(consumed / threshold * 100)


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
        if desc.computed == "ash_pan":
            return _ash_pan_percent(
                self.coordinator.data.get("estado") or {},
                self.coordinator.data.get("config") or {},
            )
        data = self.coordinator.data.get(desc.source) or {}
        raw = desc.value_fn(data) if desc.value_fn else None
        if desc.alarm_field:
            info = lookup_alarm(self._boiler_model, raw)
            if info is None:
                return None
            return info["display"]
        return raw

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        desc: IConnectSensorDescription = self.entity_description  # type: ignore[assignment]
        if desc.computed == "ash_pan":
            estado = self.coordinator.data.get("estado") or {}
            config = self.coordinator.data.get("config") or {}
            return {
                "kg_since_empty": _num(estado.get("contadorkgpelletsconsumido")),
                "threshold_kg": _num(config.get("e_ceni")),
            }
        if not desc.alarm_field:
            return None
        estado = self.coordinator.data.get("estado") or {}
        return alarm_extra_attributes(
            self._boiler_model, estado.get(desc.alarm_field)
        )
