"""Climate entities for heating zones."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import IConnectApiError
from .const import (
    DOMAIN,
    FLOW_SETPOINT_MAX,
    FLOW_SETPOINT_MIN,
    FLOW_SETPOINT_STEP,
    MODE_HEATING_ONLY,
    MODE_OFF,
    MODE_SUMMER,
    MODE_WINTER,
    ZONE_ACS,
    ZONE_CD,
    ZONE_CM1,
    ZONE_CM2,
)
from .coordinator import IConnectCoordinator
from .device_info import iconnect_device_info
from .schedule_format import heating_program_type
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

_ZONE_TRANSLATION_KEYS = {
    ZONE_CD: "heating_cd",
    ZONE_CM1: "heating_cm1",
    ZONE_CM2: "heating_cm2",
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
    """ACS: current water (temprealacs) vs shared impuls (tempconsignacd)."""

    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    _attr_min_temp = FLOW_SETPOINT_MIN
    _attr_max_temp = FLOW_SETPOINT_MAX
    _attr_target_temperature_step = FLOW_SETPOINT_STEP
    _attr_has_entity_name = True
    _attr_translation_key = "acs"

    def __init__(self, coordinator: IConnectCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.boiler_id}_acs_climate"
        self._attr_device_info = iconnect_device_info(coordinator)
        self._optimistic_target: float | None = None
        self._optimistic_preset: str | None = None
        # familia 1: only one impuls (tempconsignacd); no separate ACS manual preset.
        config = coordinator.data.get("config") or {}
        if config.get("familia") == 1:
            self._attr_preset_modes = ["eco", "boost", "home"]
        else:
            self._attr_preset_modes = ["eco", "boost", "home", "comfort"]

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
        if self._acs_circuit_disabled():
            return False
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
        """Actual ACS water temperature (sonda ACS → temprealacs)."""
        return valid_temp(self._estado().get("temprealacs"), lo=5.0, hi=95.0)

    def _boiler_mode(self) -> int | None:
        try:
            return int(self._estado().get("modofunccaldera"))
        except (TypeError, ValueError):
            return None

    def _acs_circuit_disabled(self) -> bool:
        """App treats ACS as unavailable when boiler is off or heating-only."""
        return self._boiler_mode() in (MODE_OFF, MODE_HEATING_ONLY)

    def _acs_effectively_off(self) -> bool:
        """True when ACS has no active demand path (circuit or eco/plus/program)."""
        if self._acs_circuit_disabled():
            return True
        if self._in_program:
            return False
        e = self._estado()
        if e.get("m_plusdx") in (True, 1, "1") or e.get("m_ecodx") in (
            True,
            1,
            "1",
        ):
            return False
        if not self._familia1 and self._truthy(e.get("modomanualacs")):
            return False
        return True

    def _flow_impuls(self) -> float | None:
        """Shared boiler flow setpoint — only impuls the boiler accepts."""
        return parse_flow_value(self._estado().get("tempconsignacd"))

    @property
    def target_temperature(self) -> float | None:
        """Same consigna impuls as the Number entity (tempconsignacd)."""
        if self._acs_effectively_off():
            return None
        if self._optimistic_target is not None:
            return self._optimistic_target
        return self._flow_impuls()

    @property
    def hvac_mode(self) -> HVACMode:
        if self._familia1:
            return HVACMode.OFF if self._acs_effectively_off() else HVACMode.HEAT
        if self._boiler_mode() in (MODE_OFF, MODE_HEATING_ONLY):
            return HVACMode.OFF
        return HVACMode.HEAT

    @property
    def hvac_action(self) -> HVACAction | None:
        """Escalfa només mentre hi ha demanda i encara no s'ha arribat a l'impuls."""
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF

        current = self.current_temperature
        target = self.target_temperature
        e = self._estado()
        demand = self._truthy(e.get("demandaacs"))
        pump = self._truthy(e.get("bombaacs"))

        # Already at / above flow setpoint → idle (ACS does not overshoot on purpose).
        if (
            current is not None
            and target is not None
            and current >= target - 0.5
        ):
            return HVACAction.IDLE

        if demand or (pump and current is not None and target is not None and current < target):
            return HVACAction.HEATING

        return HVACAction.IDLE

    @property
    def preset_mode(self) -> str | None:
        if self._optimistic_preset is not None:
            return self._optimistic_preset
        if self._acs_circuit_disabled():
            return None
        e = self._estado()
        # Program only when not in manual ACS (modomanualacs).
        if self._in_program:
            return "home"  # built-in preset → calendar icon; UI label = Programa
        if self._familia1:
            if e.get("m_plusdx") in (True, 1, "1"):
                return "boost"  # Plus
            if e.get("m_ecodx") in (True, 1, "1"):
                return "eco"
            return None
        if self._truthy(e.get("modomanualacs")):
            return "comfort"
        return "home"

    def _acs_preset_from_estado(self) -> str | None:
        """Preset derived from API only (ignores optimistic)."""
        if self._acs_circuit_disabled():
            return None
        e = self._estado()
        if e.get("modomanualacs") not in (True, 1, "1"):
            return "home"
        if self._familia1:
            if e.get("m_plusdx") in (True, 1, "1"):
                return "boost"
            if e.get("m_ecodx") in (True, 1, "1"):
                return "eco"
            return None
        if self._truthy(e.get("modomanualacs")):
            return "comfort"
        return "home"

    def _clear_optimistic_preset_if_synced(self) -> None:
        if (
            self._optimistic_preset is not None
            and self._acs_preset_from_estado() == self._optimistic_preset
        ):
            self._optimistic_preset = None

    @callback
    def _handle_coordinator_update(self) -> None:
        self._clear_optimistic_preset_if_synced()
        super()._handle_coordinator_update()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        current = self.current_temperature
        target = self.target_temperature
        delta = None
        if current is not None and target is not None:
            delta = round(target - current, 1)
        e = self._estado()
        return {
            "water_temperature": current,
            "flow_setpoint": target,
            "demand": self._truthy(e.get("demandaacs")),
            "pump": self._truthy(e.get("bombaacs")),
            "delta_to_target": delta,
            "familia": self._config().get("familia"),
        }

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Write the shared boiler flow impuls (tempconsignacd)."""
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        target = round_flow_setpoint(float(temperature))
        self._optimistic_target = target
        try:
            await self.coordinator.api.async_set_estado(
                self.coordinator.boiler_id,
                {"tempconsignacd": target},
            )
        except IConnectApiError as err:
            self._optimistic_target = None
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()
        if self._flow_impuls() is not None:
            self._optimistic_target = None

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        self._optimistic_preset = preset_mode
        self.async_write_ha_state()
        try:
            if preset_mode == "home":
                # Programa horari ACS — impuls remains tempconsignacd
                await api.async_set_modo_programa(
                    bid,
                    ZONE_ACS,
                    {"programacion": "ACS", "modoSeleccion": "termostato2"},
                )
            elif preset_mode in ("eco", "boost"):
                # App blocks eco/plus while schedule is active — leave program first.
                await api.async_set_modo_programa(
                    bid,
                    ZONE_ACS,
                    {"programacion": False, "modoSeleccion": "termostato2"},
                )
                await asyncio.sleep(0.8)
                await api.async_set_temp_manual(
                    bid,
                    ZONE_ACS,
                    {
                        "modoSeleccion": "termostato2",
                        "modoEcoPlus": 1 if preset_mode == "eco" else 2,
                    },
                )
            elif preset_mode == "comfort" and not self._familia1:
                # Non–familia 1 only: separate ACS manual setpoint
                target = self.target_temperature or 50.0
                if self._in_program:
                    await api.async_set_modo_programa(
                        bid,
                        ZONE_ACS,
                        {"programacion": False, "modoSeleccion": "temp"},
                    )
                    await asyncio.sleep(0.8)
                await api.async_set_temp_manual(
                    bid,
                    ZONE_ACS,
                    {
                        "modoSeleccion": "temp",
                        "tempConsigna": round_flow_setpoint(target),
                    },
                )
            else:
                self._optimistic_preset = None
                return
        except IConnectApiError as err:
            self._optimistic_preset = None
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()
        self._clear_optimistic_preset_if_synced()
        self.async_write_ha_state()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Toggle ACS via boiler operating mode (familia 1) or eco/plus OFF.

        On BioClass familia 1, ACS Off in the app menu (modoEcoPlus 0) only
        leaves manual profile OFF — it does not clear circuit demand the way
        switching to heating-only / boiler off does (same as Mode select).
        """
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        try:
            if hvac_mode == HVACMode.OFF:
                if self._familia1:
                    modo = self._boiler_mode()
                    if modo == MODE_WINTER:
                        # Keep heating; disable ACS circuit
                        await api.async_set_operating_mode(bid, MODE_HEATING_ONLY)
                    elif modo == MODE_SUMMER:
                        await api.async_set_operating_mode(bid, MODE_OFF)
                    # Already 0/1 → ACS circuit already disabled
                else:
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
                if self._familia1:
                    modo = self._boiler_mode()
                    if modo == MODE_OFF:
                        await api.async_set_operating_mode(bid, MODE_SUMMER)
                    elif modo == MODE_HEATING_ONLY:
                        await api.async_set_operating_mode(bid, MODE_WINTER)
                    elif self._acs_effectively_off():
                        # Winter/summer but ACS profile OFF → eco
                        await api.async_set_temp_manual(
                            bid,
                            ZONE_ACS,
                            {"modoSeleccion": "termostato2", "modoEcoPlus": 1},
                        )
                elif self.hvac_mode == HVACMode.OFF:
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
    # App: Manual vs Programa (modomanualcd) — same pattern as ACS schedule toggle.
    _attr_preset_modes = ["home", "comfort"]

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
        self._attr_unique_id = f"{coordinator.boiler_id}_{zone}_climate"
        self._attr_device_info = iconnect_device_info(coordinator)
        self._optimistic_preset: str | None = None
        if zone_alias:
            self._attr_translation_key = "heating_named"
            self._attr_translation_placeholders = {"name": str(zone_alias)}
        else:
            self._attr_translation_key = _ZONE_TRANSLATION_KEYS[zone]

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
    def _in_program(self) -> bool:
        """False modomanual* → following weekly schedule (same as ACS)."""
        return not self._truthy(self._estado().get(self._fields["manual"]))

    def _modo_seleccion(self) -> str:
        return "termostato" if self._is_thermostat_mode else "temp"

    def _heating_program_type(self) -> str:
        return heating_program_type(
            self.coordinator.data.get("config_caldera") or {}
        )

    @property
    def supported_features(self) -> ClimateEntityFeature:
        feats = (
            ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
            | ClimateEntityFeature.PRESET_MODE
        )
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

    def _preset_from_estado(self) -> str | None:
        if self.hvac_mode == HVACMode.OFF:
            return None
        return "home" if self._in_program else "comfort"

    @property
    def preset_mode(self) -> str | None:
        if self._optimistic_preset is not None:
            return self._optimistic_preset
        return self._preset_from_estado()

    def _clear_optimistic_preset_if_synced(self) -> None:
        if (
            self._optimistic_preset is not None
            and self._preset_from_estado() == self._optimistic_preset
        ):
            self._optimistic_preset = None

    @callback
    def _handle_coordinator_update(self) -> None:
        self._clear_optimistic_preset_if_synced()
        super()._handle_coordinator_update()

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
        if preset_mode not in ("home", "comfort"):
            return
        self._optimistic_preset = preset_mode
        self.async_write_ha_state()
        seleccion = self._modo_seleccion()
        if preset_mode == "home":
            payload = {
                "programacion": self._heating_program_type(),
                "modoSeleccion": seleccion,
            }
        else:
            payload = {"programacion": False, "modoSeleccion": seleccion}
        try:
            await self.coordinator.api.async_set_modo_programa(
                self.coordinator.boiler_id, self._zone, payload
            )
        except IConnectApiError as err:
            self._optimistic_preset = None
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()
        self._clear_optimistic_preset_if_synced()
        self.async_write_ha_state()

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

