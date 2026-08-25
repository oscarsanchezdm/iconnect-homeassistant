"""Climate entities for heating zones and ACS."""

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

# HA only allows standard HVACMode values. Map Domusa profiles onto them and
# translate labels in strings/translations (heat/auto → Eco/Plus or Confort/Reduït).
_PRESET_PROGRAM = "home"
_PRESET_MANUAL = "comfort"

_ZONE_FIELDS = {
    ZONE_CD: {
        "enabled_config": "circuitomezclado1",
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
    """ACS: HVAC Off/Eco/Plus + presets Manual/Programa.

    HA colours: HEAT=orange→Plus, AUTO=green→Eco. Profiles and Manual/Programa
    are independent (same as the app slider + program toggle).
    """

    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO]
    _attr_preset_modes = [_PRESET_PROGRAM, _PRESET_MANUAL]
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
        self._optimistic_hvac: HVACMode | None = None
        self._optimistic_preset: str | None = None
        # Remember Manual/Programa (+ last profile) while ACS circuit is off.
        self._saved_preset: str | None = None
        self._saved_hvac: HVACMode | None = None

    def _estado(self) -> dict[str, Any]:
        return self.coordinator.data.get("estado") or {}

    def _config(self) -> dict[str, Any]:
        return self.coordinator.data.get("config") or {}

    def _truthy(self, val: Any) -> bool:
        return val in (True, 1, "1", "true")

    @property
    def _familia1(self) -> bool:
        return self._config().get("familia") == 1

    def _in_program_from_estado(self) -> bool:
        """Weekly schedule active (modomanualacs=0), even when ACS circuit is off."""
        return self._estado().get("modomanualacs") not in (True, 1, "1")

    @property
    def _in_program(self) -> bool:
        if self._acs_circuit_disabled():
            return False
        return self._in_program_from_estado()

    def _hvac_from_eco_level(self, level: int) -> HVACMode:
        if level == 2:
            return HVACMode.HEAT
        if level == 1:
            return HVACMode.AUTO
        return HVACMode.OFF

    def _refresh_acs_memory(self) -> None:
        """Snapshot preset/profile while ACS is (or was) active."""
        if self._in_program_from_estado():
            self._saved_preset = _PRESET_PROGRAM
        else:
            self._saved_preset = _PRESET_MANUAL
            self._saved_hvac = self._hvac_from_eco_level(self._eco_plus_level())

    def _remembered_preset(self) -> str:
        if self._saved_preset in (_PRESET_PROGRAM, _PRESET_MANUAL):
            return self._saved_preset
        return (
            _PRESET_PROGRAM
            if self._in_program_from_estado()
            else _PRESET_MANUAL
        )

    @property
    def _acs_is_off(self) -> bool:
        return self._acs_circuit_disabled() or self._hvac_from_estado() == HVACMode.OFF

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
        return valid_temp(self._estado().get("temprealacs"), lo=5.0, hi=95.0)

    def _boiler_mode(self) -> int | None:
        try:
            return int(self._estado().get("modofunccaldera"))
        except (TypeError, ValueError):
            return None

    def _acs_circuit_disabled(self) -> bool:
        """App treats ACS as unavailable when boiler is off or heating-only."""
        return self._boiler_mode() in (MODE_OFF, MODE_HEATING_ONLY)

    def _eco_plus_level(self) -> int:
        """0=off, 1=eco, 2=plus (modotermoacs / m_ecodx / m_plusdx)."""
        e = self._estado()
        if e.get("m_plusdx") in (True, 1, "1"):
            return 2
        if e.get("m_ecodx") in (True, 1, "1"):
            return 1
        # Fallback: modotermoacs holds 0/1/2 on some frames
        try:
            level = int(e.get("modotermoacs", 0))
        except (TypeError, ValueError):
            return 0
        return level if level in (0, 1, 2) else 0

    def _flow_impuls(self) -> float | None:
        return parse_flow_value(self._estado().get("tempconsignacd"))

    def _hvac_from_estado(self) -> HVACMode:
        if self._acs_circuit_disabled():
            return HVACMode.OFF
        level = self._eco_plus_level()
        if level == 2:
            return HVACMode.HEAT  # Plus (orange)
        if level == 1:
            return HVACMode.AUTO  # Eco (green)
        return HVACMode.OFF

    def _preset_from_estado(self) -> str | None:
        if self._acs_circuit_disabled():
            return self._remembered_preset()
        preset = (
            _PRESET_PROGRAM
            if self._in_program_from_estado()
            else _PRESET_MANUAL
        )
        self._saved_preset = preset
        if preset == _PRESET_MANUAL:
            self._saved_hvac = self._hvac_from_estado()
        return preset

    def _clear_optimistic_if_synced(self) -> None:
        if (
            self._optimistic_hvac is not None
            and self._hvac_from_estado() == self._optimistic_hvac
        ):
            self._optimistic_hvac = None
        if (
            self._optimistic_preset is not None
            and self._preset_from_estado() == self._optimistic_preset
        ):
            self._optimistic_preset = None

    @callback
    def _handle_coordinator_update(self) -> None:
        if not self._acs_circuit_disabled():
            self._refresh_acs_memory()
        self._clear_optimistic_if_synced()
        super()._handle_coordinator_update()

    @property
    def target_temperature(self) -> float | None:
        if self.hvac_mode == HVACMode.OFF and not self._in_program_from_estado():
            return None
        if self._optimistic_target is not None:
            return self._optimistic_target
        return self._flow_impuls()

    @property
    def hvac_mode(self) -> HVACMode:
        if self._optimistic_hvac is not None:
            return self._optimistic_hvac
        return self._hvac_from_estado()

    @property
    def hvac_action(self) -> HVACAction | None:
        if self.hvac_mode == HVACMode.OFF and not self._in_program_from_estado():
            return HVACAction.OFF

        current = self.current_temperature
        target = self.target_temperature
        e = self._estado()
        demand = self._truthy(e.get("demandaacs"))
        pump = self._truthy(e.get("bombaacs"))

        if (
            current is not None
            and target is not None
            and current >= target - 0.5
        ):
            return HVACAction.IDLE

        if demand or (
            pump and current is not None and target is not None and current < target
        ):
            return HVACAction.HEATING

        return HVACAction.IDLE

    @property
    def preset_mode(self) -> str | None:
        if self._optimistic_preset is not None:
            return self._optimistic_preset
        return self._preset_from_estado()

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
            "eco_plus": self._eco_plus_level(),
        }

    async def _async_ensure_acs_circuit(self) -> None:
        """Re-enable ACS circuit if boiler mode left it disabled."""
        modo = self._boiler_mode()
        if modo == MODE_OFF:
            await self.coordinator.api.async_set_operating_mode(
                self.coordinator.boiler_id, MODE_SUMMER
            )
        elif modo == MODE_HEATING_ONLY:
            await self.coordinator.api.async_set_operating_mode(
                self.coordinator.boiler_id, MODE_WINTER
            )

    async def _async_leave_program_if_needed(self) -> None:
        if not self._in_program_from_estado():
            return
        await self.coordinator.api.async_set_modo_programa(
            self.coordinator.boiler_id,
            ZONE_ACS,
            {"programacion": False, "modoSeleccion": "termostato2"},
        )
        await asyncio.sleep(0.8)

    async def _async_turn_acs_off(self) -> None:
        """Disable ACS without leaving the weekly program (modomanualacs unchanged)."""
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        if self._familia1:
            modo = self._boiler_mode()
            if modo == MODE_WINTER:
                await api.async_set_operating_mode(bid, MODE_HEATING_ONLY)
            elif modo == MODE_SUMMER:
                await api.async_set_operating_mode(bid, MODE_OFF)
            return
        if not self._acs_circuit_disabled():
            await api.async_set_temp_manual(
                bid,
                ZONE_ACS,
                {"modoSeleccion": "termostato2", "modoEcoPlus": 0},
            )

    async def _async_restore_acs_on(
        self, hvac_mode: HVACMode, *, from_off: bool
    ) -> None:
        """Turn ACS on respecting remembered Manual/Programa."""
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        preset = self._remembered_preset()
        await self._async_ensure_acs_circuit()
        if preset == _PRESET_PROGRAM and from_off:
            await api.async_set_modo_programa(
                bid,
                ZONE_ACS,
                {"programacion": "ACS", "modoSeleccion": "termostato2"},
            )
            return
        if self._in_program_from_estado():
            await self._async_leave_program_if_needed()
        level = 1 if hvac_mode == HVACMode.AUTO else 2
        await self._async_set_eco_plus(level)

    async def _async_set_eco_plus(self, level: int) -> None:
        await self.coordinator.api.async_set_temp_manual(
            self.coordinator.boiler_id,
            ZONE_ACS,
            {
                "modoManual": True,
                "programacion": False,
                "modoSeleccion": "termostato2",
                "modoEcoPlus": level,
            },
        )

    async def async_set_temperature(self, **kwargs: Any) -> None:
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
        if preset_mode not in (_PRESET_PROGRAM, _PRESET_MANUAL):
            return
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        self._optimistic_preset = preset_mode
        self.async_write_ha_state()
        try:
            if preset_mode == _PRESET_PROGRAM:
                await self._async_ensure_acs_circuit()
                await api.async_set_modo_programa(
                    bid,
                    ZONE_ACS,
                    {"programacion": "ACS", "modoSeleccion": "termostato2"},
                )
            else:
                # Keep current Eco/Plus when leaving the weekly program.
                level = self._eco_plus_level() or 1
                await self._async_ensure_acs_circuit()
                await self._async_leave_program_if_needed()
                await self._async_set_eco_plus(level)
                self._optimistic_hvac = (
                    HVACMode.HEAT if level == 2 else HVACMode.AUTO
                )
        except IConnectApiError as err:
            self._optimistic_preset = None
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()
        self._clear_optimistic_if_synced()
        self.async_write_ha_state()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Off / Plus / Eco — restore remembered Manual/Programa when turning back on."""
        if hvac_mode not in (HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO):
            return
        was_off = self._acs_is_off
        if hvac_mode == HVACMode.OFF:
            self._refresh_acs_memory()
            self._optimistic_hvac = HVACMode.OFF
            self._optimistic_preset = self._remembered_preset()
        else:
            self._optimistic_hvac = hvac_mode
            if was_off:
                self._optimistic_preset = self._remembered_preset()
            else:
                self._optimistic_preset = _PRESET_MANUAL
        self.async_write_ha_state()
        try:
            if hvac_mode == HVACMode.OFF:
                await self._async_turn_acs_off()
            else:
                await self._async_restore_acs_on(hvac_mode, from_off=was_off)
        except IConnectApiError as err:
            self._optimistic_hvac = None
            self._optimistic_preset = None
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()
        self._clear_optimistic_if_synced()
        self.async_write_ha_state()


class IConnectZoneClimate(CoordinatorEntity[IConnectCoordinator], ClimateEntity):
    """Heating zone: HVAC Off/Confort/Reduït + presets Manual/Programa.

    HA HVACMode.HEAT → Confort, HVACMode.AUTO → Reduït (labels via translations).
    """

    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO]
    _attr_preset_modes = [_PRESET_PROGRAM, _PRESET_MANUAL]
    _attr_min_temp = 10.0
    _attr_max_temp = 35.0
    _attr_target_temperature_step = 0.5
    _attr_has_entity_name = True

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
        self._optimistic_hvac: HVACMode | None = None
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
        return not self._truthy(self._estado().get(self._fields["manual"]))

    def _modo_seleccion(self) -> str:
        return "termostato" if self._is_thermostat_mode else "temp"

    def _heating_program_type(self) -> str:
        return heating_program_type(
            self.coordinator.data.get("config_caldera") or {}
        )

    def _boiler_mode(self) -> int | None:
        try:
            return int(self._estado().get("modofunccaldera"))
        except (TypeError, ValueError):
            return None

    def _heating_circuit_off(self) -> bool:
        return self._boiler_mode() in (MODE_OFF, MODE_SUMMER)

    def _is_comfort(self) -> bool:
        """Active comfort (1) vs reduced (0) — manual vs program field."""
        e = self._estado()
        if self._in_program:
            return self._truthy(e.get(self._fields["comfort"]))
        return self._truthy(e.get(self._fields["manual_comfort"]))

    def _hvac_from_estado(self) -> HVACMode:
        if self._heating_circuit_off():
            return HVACMode.OFF
        return HVACMode.HEAT if self._is_comfort() else HVACMode.AUTO

    def _preset_from_estado(self) -> str | None:
        if self._heating_circuit_off():
            return None
        return _PRESET_PROGRAM if self._in_program else _PRESET_MANUAL

    def _clear_optimistic_if_synced(self) -> None:
        if (
            self._optimistic_hvac is not None
            and self._hvac_from_estado() == self._optimistic_hvac
        ):
            self._optimistic_hvac = None
        if (
            self._optimistic_preset is not None
            and self._preset_from_estado() == self._optimistic_preset
        ):
            self._optimistic_preset = None

    @callback
    def _handle_coordinator_update(self) -> None:
        self._clear_optimistic_if_synced()
        super()._handle_coordinator_update()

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
        if self._optimistic_hvac is not None:
            return self._optimistic_hvac
        return self._hvac_from_estado()

    @property
    def hvac_action(self) -> HVACAction | None:
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if self._truthy(self._estado().get(self._fields["demand"])):
            return HVACAction.HEATING
        return HVACAction.IDLE

    @property
    def preset_mode(self) -> str | None:
        if self._optimistic_preset is not None:
            return self._optimistic_preset
        return self._preset_from_estado()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        e = self._estado()
        return {
            "zone": self._zone,
            "thermostat_mode": self._is_thermostat_mode,
            "manual_mode": self._truthy(e.get(self._fields["manual"])),
            "comfort": self._is_comfort(),
            "thermo_contact": self._truthy(e.get(self._fields["thermo_contact"])),
            "flow_temperature": valid_temp(
                e.get(self._fields["flow_current"]), lo=0, hi=95
            ),
            "flow_setpoint": valid_temp(
                e.get(self._fields["flow_target"]), lo=20, hi=90
            ),
            "ambient_setpoint": valid_temp(e.get(self._fields["target"]), lo=5, hi=40),
        }

    async def _async_ensure_heating_on(self) -> None:
        if self._heating_circuit_off():
            await self.coordinator.api.async_set_operating_mode(
                self.coordinator.boiler_id, MODE_WINTER
            )

    async def _async_leave_heating_program_if_needed(self) -> None:
        """setTempManual does not set modomanual* — leave program first."""
        if not self._in_program:
            return
        await self.coordinator.api.async_set_modo_programa(
            self.coordinator.boiler_id,
            self._zone,
            {"programacion": False, "modoSeleccion": self._modo_seleccion()},
        )
        await asyncio.sleep(0.8)

    async def _async_apply_comfort_profile(self, comfort: bool) -> None:
        """Set manual confort/reduït (app: modoConfort boolean + termostato)."""
        await self.coordinator.api.async_set_temp_manual(
            self.coordinator.boiler_id,
            self._zone,
            {
                "modoSeleccion": self._modo_seleccion(),
                "modoConfort": bool(comfort),
            },
        )

    async def _async_set_comfort(self, comfort: bool) -> None:
        await self._async_leave_heating_program_if_needed()
        await self._async_apply_comfort_profile(comfort)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None or self._is_thermostat_mode:
            return
        try:
            await self.coordinator.api.async_set_temp_manual(
                self.coordinator.boiler_id,
                self._zone,
                {
                    "modoSeleccion": "temp",
                    "tempConsigna": float(temperature),
                },
            )
        except IConnectApiError as err:
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in (_PRESET_PROGRAM, _PRESET_MANUAL):
            return
        self._optimistic_preset = preset_mode
        self.async_write_ha_state()
        seleccion = self._modo_seleccion()
        try:
            await self._async_ensure_heating_on()
            if preset_mode == _PRESET_PROGRAM:
                await self.coordinator.api.async_set_modo_programa(
                    self.coordinator.boiler_id,
                    self._zone,
                    {
                        "programacion": self._heating_program_type(),
                        "modoSeleccion": seleccion,
                    },
                )
            else:
                # Keep current Confort/Reduït when switching to Manual.
                await self._async_set_comfort(self._is_comfort())
        except IConnectApiError as err:
            self._optimistic_preset = None
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()
        self._clear_optimistic_if_synced()
        self.async_write_ha_state()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Off / Confort (heat) / Reduït (auto)."""
        if hvac_mode not in (HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO):
            return
        was_off = self._heating_circuit_off()
        comfort = hvac_mode == HVACMode.HEAT
        self._optimistic_hvac = hvac_mode
        if hvac_mode != HVACMode.OFF:
            self._optimistic_preset = _PRESET_MANUAL
        self.async_write_ha_state()
        try:
            if hvac_mode == HVACMode.OFF:
                config = self._config()
                target = MODE_SUMMER if self._truthy(config.get("acs")) else MODE_OFF
                await self.coordinator.api.async_set_operating_mode(
                    self.coordinator.boiler_id, target
                )
            else:
                await self._async_ensure_heating_on()
                # Boiler restores the previous profile when winter mode returns — wait
                # for that ack, then apply the mode the user selected in HA.
                if was_off:
                    await self.coordinator.async_refresh_after_write()
                await self._async_set_comfort(comfort)
        except IConnectApiError as err:
            self._optimistic_hvac = None
            self._optimistic_preset = None
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()
        self._clear_optimistic_if_synced()
        self.async_write_ha_state()
