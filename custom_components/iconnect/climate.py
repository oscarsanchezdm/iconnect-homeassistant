"""Climate entities for heating zones."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import IConnectApiError
from .const import (
    DOMAIN,
    FLOW_SETPOINT_MAX,
    FLOW_SETPOINT_MIN,
    FLOW_SETPOINT_STEP,
    ZONE_ACS,
    ZONE_CD,
    ZONE_CM1,
    ZONE_CM2,
)
from .coordinator import IConnectCoordinator
from .device_info import iconnect_device_info
from .util import (
    api_error,
    parse_flow_value,
    round_flow_setpoint,
    valid_temp,
)

_ZONE_FIELDS = {
    ZONE_CD: {
        "enabled_config": "circuitomezclado1",  # CD always on unless only mixed; see setup
        "gestion_amb": "modogestiontempambcd",
        "current": "tempambientecd",
        "target": "tempambienteconsignacd",
        "manual": "modomanualcd",
        "comfort": "modoconfortcd",
        "manual_comfort": "modomanualconfortcd",
        "demand": "demandacalefaccioncd",
        "flow_current": "temprealcd",
        "flow_target": "tempconsignacd",
        "thermo_contact": "termostatoambientecd",
        "alias_index": 0,
    },
    ZONE_CM1: {
        "enabled_config": "circuitomezclado1",
        "gestion_amb": "modogestiontempambcm1",
        "current": "tempambientecm1",
        "target": "tempambienteconsignacm1",
        "manual": "modomanualcm1",
        "comfort": "modoconfortcm1",
        "manual_comfort": "modomanualconfortcm1",
        "demand": "demandacalefaccioncm1",
        "flow_current": "tempsondacm1",
        "flow_target": "tempconsignacm1",
        "thermo_contact": "termostatoambientecm1",
        "alias_index": 1,
    },
    ZONE_CM2: {
        "enabled_config": "circuitomezclado2",
        "gestion_amb": "modogestiontempambcm2",
        "current": "tempambientecm2",
        "target": "tempambienteconsignacm2",
        "manual": "modomanualcm2",
        "comfort": "modoconfortcm2",
        "manual_comfort": "modomanualconfortcm2",
        "demand": "demandacalefaccioncm2",
        "flow_current": "tempsondacm2",
        "flow_target": "tempconsignacm2",
        "thermo_contact": "termostatoambientecm2",
        "alias_index": 2,
    },
}

_DEFAULT_LABELS = {
    ZONE_CD: "Calefacció",
    ZONE_CM1: "Calefacció mescla 1",
    ZONE_CM2: "Calefacció mescla 2",
}


def _zone_enabled(zone: str, config: dict[str, Any]) -> bool:
    """CD is always present on Bioclass IC; mixed circuits follow config flags."""
    if zone == ZONE_CD:
        return True
    return config.get(_ZONE_FIELDS[zone]["enabled_config"]) in (True, 1, "1", "true")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: IConnectCoordinator = hass.data[DOMAIN][entry.entry_id]
    config = coordinator.data.get("config") or {}
    aliases = entry.data.get("alias_zonas") or []
    entities: list[ClimateEntity] = [
        IConnectZoneClimate(coordinator, zone, aliases)
        for zone in _ZONE_FIELDS
        if _zone_enabled(zone, config)
    ]
    if config.get("acs") in (True, 1, "1", "true", None):
        entities.append(IConnectAcsClimate(coordinator))
    async_add_entities(entities)


class IConnectAcsClimate(CoordinatorEntity[IConnectCoordinator], ClimateEntity):
    """ACS as a thermostat: current (temprealacs) vs flow setpoint (tempconsignaacs)."""

    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    _attr_min_temp = FLOW_SETPOINT_MIN
    _attr_max_temp = FLOW_SETPOINT_MAX
    _attr_target_temperature_step = FLOW_SETPOINT_STEP
    _attr_has_entity_name = True
    _attr_name = "ACS"
    _attr_translation_key = "acs"
    _attr_preset_modes = ["eco", "boost", "home", "comfort"]

    def __init__(self, coordinator: IConnectCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.boiler_id}_acs_climate"
        self._attr_device_info = iconnect_device_info(coordinator)
        self._optimistic_target: float | None = None

    def _estado(self) -> dict[str, Any]:
        return self.coordinator.data.get("estado") or {}

    def _config(self) -> dict[str, Any]:
        return self.coordinator.data.get("config") or {}

    def _truthy(self, val: Any) -> bool:
        return val in (True, 1, "1", "true")

    @property
    def _familia1(self) -> bool:
        return self._config().get("familia") == 1

    @property
    def _in_program(self) -> bool:
        return self._estado().get("modomanualacs") not in (True, 1, "1")

    @property
    def supported_features(self) -> ClimateEntityFeature:
        return (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
            | ClimateEntityFeature.PRESET_MODE
        )

    @property
    def current_temperature(self) -> float | None:
        return valid_temp(self._estado().get("temprealacs"), lo=0, hi=95)

    @property
    def target_temperature(self) -> float | None:
        parsed = parse_flow_value(self._estado().get("tempconsignaacs"))
        if parsed is not None:
            self._optimistic_target = None
            return parsed
        return self._optimistic_target

    @property
    def hvac_mode(self) -> HVACMode:
        e = self._estado()
        if self._familia1:
            if self._in_program:
                return HVACMode.HEAT
            if e.get("m_plusdx") in (True, 1, "1") or e.get("m_ecodx") in (
                True,
                1,
                "1",
            ):
                return HVACMode.HEAT
            # Numeric temp mode (manual impuls) also counts as HEAT
            if parse_flow_value(e.get("tempconsignaacs")) is not None:
                return HVACMode.HEAT
            return HVACMode.OFF
        if e.get("modofunccaldera") == 0:
            return HVACMode.OFF
        return HVACMode.HEAT

    @property
    def hvac_action(self) -> HVACAction | None:
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if self._truthy(self._estado().get("demandaacs")):
            return HVACAction.HEATING
        return HVACAction.IDLE

    @property
    def preset_mode(self) -> str | None:
        e = self._estado()
        if self._in_program:
            return "home"  # built-in preset → calendar icon; UI label = Programa
        if self._familia1:
            if e.get("m_plusdx") in (True, 1, "1"):
                return "boost"  # Plus
            if e.get("m_ecodx") in (True, 1, "1"):
                return "eco"
            if parse_flow_value(e.get("tempconsignaacs")) is not None:
                return "comfort"  # Manual (impuls)
            return None
        if self._truthy(e.get("modomanualacs")):
            return "comfort"
        return "home"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        current = self.current_temperature
        target = self.target_temperature
        delta = None
        if current is not None and target is not None:
            delta = round(target - current, 1)
        e = self._estado()
        return {
            "demand": self._truthy(e.get("demandaacs")),
            "pump": self._truthy(e.get("bombaacs")),
            "delta_to_target": delta,
            "familia": self._config().get("familia"),
        }

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        target = round_flow_setpoint(float(temperature))
        self._optimistic_target = target
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        try:
            if self._familia1 and self._in_program:
                await api.async_set_modo_programa(
                    bid,
                    ZONE_ACS,
                    {"programacion": False, "modoSeleccion": "termostato2"},
                )
            await api.async_set_temp_manual(
                bid,
                ZONE_ACS,
                {"modoSeleccion": "temp", "tempConsigna": target},
            )
        except IConnectApiError as err:
            self._optimistic_target = None
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        try:
            if preset_mode == "home":
                # Programa horari ACS
                await api.async_set_modo_programa(
                    bid,
                    ZONE_ACS,
                    {"programacion": "ACS", "modoSeleccion": "termostato2"},
                )
            elif preset_mode in ("eco", "boost"):
                if self._in_program:
                    await api.async_set_modo_programa(
                        bid,
                        ZONE_ACS,
                        {"programacion": False, "modoSeleccion": "termostato2"},
                    )
                await api.async_set_temp_manual(
                    bid,
                    ZONE_ACS,
                    {
                        "modoSeleccion": "termostato2",
                        "modoEcoPlus": 1 if preset_mode == "eco" else 2,
                    },
                )
            elif preset_mode == "comfort":
                # Manual: consigna d'impuls numèrica
                target = self.target_temperature or 50.0
                if self._in_program:
                    await api.async_set_modo_programa(
                        bid,
                        ZONE_ACS,
                        {
                            "programacion": False,
                            "modoSeleccion": (
                                "termostato2" if self._familia1 else "temp"
                            ),
                        },
                    )
                await api.async_set_temp_manual(
                    bid,
                    ZONE_ACS,
                    {
                        "modoSeleccion": "temp",
                        "tempConsigna": round_flow_setpoint(target),
                    },
                )
            else:
                return
        except IConnectApiError as err:
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        try:
            if hvac_mode == HVACMode.OFF:
                if self._in_program:
                    await api.async_set_modo_programa(
                        bid,
                        ZONE_ACS,
                        {"programacion": False, "modoSeleccion": "termostato2"},
                    )
                await api.async_set_temp_manual(
                    bid,
                    ZONE_ACS,
                    {"modoSeleccion": "termostato2", "modoEcoPlus": 0},
                )
            else:
                # Turn ACS back on in eco (default) if it was off.
                if self.hvac_mode == HVACMode.OFF:
                    await api.async_set_temp_manual(
                        bid,
                        ZONE_ACS,
                        {"modoSeleccion": "termostato2", "modoEcoPlus": 1},
                    )
        except IConnectApiError as err:
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()


class IConnectZoneClimate(CoordinatorEntity[IConnectCoordinator], ClimateEntity):
    """Heating zone — ambient setpoint or thermostat contact (familia 1)."""

    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    _attr_min_temp = 10.0
    _attr_max_temp = 35.0
    _attr_target_temperature_step = 0.5
    _attr_has_entity_name = True
    _attr_preset_modes = ["comfort", "reduced"]

    def __init__(
        self,
        coordinator: IConnectCoordinator,
        zone: str,
        aliases: list[str],
    ) -> None:
        super().__init__(coordinator)
        self._zone = zone
        self._fields = _ZONE_FIELDS[zone]
        idx = self._fields["alias_index"]
        zone_alias = aliases[idx] if idx < len(aliases) and aliases[idx] else None
        # Always mark as heating so it is not confused with ACS
        if zone_alias:
            label = f"Calefacció ({zone_alias})"
        else:
            label = _DEFAULT_LABELS[zone]
        self._attr_unique_id = f"{coordinator.boiler_id}_{zone}_climate"
        self._attr_name = label
        self._attr_device_info = iconnect_device_info(coordinator)

    def _estado(self) -> dict[str, Any]:
        return self.coordinator.data.get("estado") or {}

    def _config(self) -> dict[str, Any]:
        return self.coordinator.data.get("config") or {}

    def _truthy(self, val: Any) -> bool:
        return val in (True, 1, "1", "true")

    @property
    def _is_thermostat_mode(self) -> bool:
        """modogestiontempamb == 0/false → contact thermostat, not ambient probe."""
        return not self._truthy(self._config().get(self._fields["gestion_amb"]))

    @property
    def supported_features(self) -> ClimateEntityFeature:
        feats = (
            ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
            | ClimateEntityFeature.PRESET_MODE
        )
        # Ambient setpoint only when the zone has a real ambient probe.
        if not self._is_thermostat_mode:
            feats |= ClimateEntityFeature.TARGET_TEMPERATURE
        return feats

    @property
    def current_temperature(self) -> float | None:
        # Thermostat-contact zones have no useful ambient reading (sentinel 150°C);
        # do not fall back to flow temp — that belongs on the Number entity.
        if self._is_thermostat_mode:
            return None
        return valid_temp(self._estado().get(self._fields["current"]), hi=45.0)

    @property
    def target_temperature(self) -> float | None:
        if self._is_thermostat_mode:
            return None
        return valid_temp(self._estado().get(self._fields["target"]), lo=5, hi=40)

    @property
    def hvac_mode(self) -> HVACMode:
        estado = self._estado()
        modo = estado.get("modofunccaldera")
        if modo in (0, 3):
            return HVACMode.OFF
        return HVACMode.HEAT

    @property
    def hvac_action(self) -> HVACAction | None:
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if self._truthy(self._estado().get(self._fields["demand"])):
            return HVACAction.HEATING
        return HVACAction.IDLE

    @property
    def preset_mode(self) -> str | None:
        e = self._estado()
        if self._truthy(e.get(self._fields["manual"])):
            comfort = e.get(self._fields["manual_comfort"])
        else:
            comfort = e.get(self._fields["comfort"])
        return "comfort" if self._truthy(comfort) else "reduced"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        e = self._estado()
        return {
            "zone": self._zone,
            "thermostat_mode": self._is_thermostat_mode,
            "manual_mode": self._truthy(e.get(self._fields["manual"])),
            "thermo_contact": self._truthy(e.get(self._fields["thermo_contact"])),
            "flow_temperature": valid_temp(
                e.get(self._fields["flow_current"]), lo=0, hi=95
            ),
            "flow_setpoint": valid_temp(
                e.get(self._fields["flow_target"]), lo=20, hi=90
            ),
            "ambient_setpoint": valid_temp(e.get(self._fields["target"]), lo=5, hi=40),
        }

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None or self._is_thermostat_mode:
            return
        new_modo = {
            "modoSeleccion": "temp",
            "tempConsigna": float(temperature),
        }
        try:
            await self.coordinator.api.async_set_temp_manual(
                self.coordinator.boiler_id, self._zone, new_modo
            )
        except IConnectApiError as err:
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        comfort = preset_mode == "comfort"
        new_modo = {
            "modoSeleccion": "termostato",
            "modoConfort": comfort,
        }
        try:
            await self.coordinator.api.async_set_temp_manual(
                self.coordinator.boiler_id, self._zone, new_modo
            )
        except IConnectApiError as err:
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        try:
            if hvac_mode == HVACMode.OFF:
                config = self._config()
                target = 3 if self._truthy(config.get("acs")) else 0
                await self.coordinator.api.async_set_operating_mode(
                    self.coordinator.boiler_id, target
                )
            else:
                await self.coordinator.api.async_set_operating_mode(
                    self.coordinator.boiler_id, 2
                )
        except IConnectApiError as err:
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()

