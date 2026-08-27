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
    LEAVE_PROGRAM_DELAY,
    acs_circuit_on,
    api_error,
    boiler_mode,
    parse_flow_value,
    round_flow_setpoint,
    truthy,
    valid_temp,
)

# HA only allows standard HVACMode values. Map Domusa profiles onto them and
# translate labels in strings/translations (heat/auto → Eco/Plus or Confort/Reduït).
_PRESET_PROGRAM = "home"
_PRESET_MANUAL = "comfort"
_HVAC_PROFILES = (HVACMode.OFF, HVACMode.HEAT, HVACMode.AUTO)

_ZONE_FIELDS = {
    ZONE_CD: {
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
    return truthy(config.get(_ZONE_FIELDS[zone]["enabled_config"]))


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
        # In-flight HVAC command (for off→on chaining while a cycle holds the lock).
        self._pending_hvac: HVACMode | None = None
        # Remember Manual/Programa while ACS circuit is off.
        self._saved_preset: str | None = None

    def _estado(self) -> dict[str, Any]:
        return self.coordinator.data.get("estado") or {}

    def _config(self) -> dict[str, Any]:
        return self.coordinator.data.get("config") or {}

    @property
    def _familia1(self) -> bool:
        return self._config().get("familia") == 1

    def _in_program_from_estado(self) -> bool:
        """Weekly schedule active (modomanualacs=0), even when ACS circuit is off."""
        return self._estado().get("modomanualacs") not in (True, 1, "1")

    def _refresh_acs_memory(self) -> None:
        """Snapshot Manual/Programa while ACS is (or was) active."""
        self._saved_preset = (
            _PRESET_PROGRAM
            if self._in_program_from_estado()
            else _PRESET_MANUAL
        )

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

    def _effective_is_off(self) -> bool:
        """Off for restore chaining — includes in-flight OFF before estado catches up."""
        if self._pending_hvac is not None:
            return self._pending_hvac == HVACMode.OFF
        if self._optimistic_hvac is not None:
            return self._optimistic_hvac == HVACMode.OFF
        return self._acs_is_off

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

    def _acs_circuit_disabled(self) -> bool:
        """App treats ACS as unavailable when boiler is off or heating-only."""
        return boiler_mode(self._estado()) in (MODE_OFF, MODE_HEATING_ONLY)

    def _eco_plus_level(self) -> int:
        """0=off, 1=eco, 2=plus (modotermoacs / m_ecodx / m_plusdx)."""
        e = self._estado()
        if e.get("m_plusdx") in (True, 1, "1"):
            return 2
        if e.get("m_ecodx") in (True, 1, "1"):
            return 1
        try:
            level = int(e.get("modotermoacs", 0))
        except (TypeError, ValueError):
            return 0
        return level if level in (0, 1, 2) else 0

    def _hvac_from_estado(self) -> HVACMode:
        if self._acs_circuit_disabled():
            return HVACMode.OFF
        return {2: HVACMode.HEAT, 1: HVACMode.AUTO}.get(
            self._eco_plus_level(), HVACMode.OFF
        )

    def _preset_from_estado(self) -> str | None:
        if self._acs_circuit_disabled():
            return self._remembered_preset()
        preset = (
            _PRESET_PROGRAM
            if self._in_program_from_estado()
            else _PRESET_MANUAL
        )
        self._saved_preset = preset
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
        if (
            self._optimistic_target is not None
            and parse_flow_value(self._estado().get("tempconsignacd"))
            == self._optimistic_target
        ):
            self._optimistic_target = None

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
        return parse_flow_value(self._estado().get("tempconsignacd"))

    @property
    def hvac_mode(self) -> HVACMode:
        if self._optimistic_hvac is not None:
            return self._optimistic_hvac
        return self._hvac_from_estado()

    @property
    def hvac_action(self) -> HVACAction | None:
        # Optimistic off must show OFF even while program flags are still stale.
        if self._optimistic_hvac == HVACMode.OFF or (
            self.hvac_mode == HVACMode.OFF and not self._in_program_from_estado()
        ):
            return HVACAction.OFF

        current = self.current_temperature
        target = self.target_temperature
        e = self._estado()
        demand = truthy(e.get("demandaacs"))
        pump = truthy(e.get("bombaacs"))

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
            "demand": truthy(e.get("demandaacs")),
            "pump": truthy(e.get("bombaacs")),
            "delta_to_target": delta,
            "familia": self._config().get("familia"),
            "eco_plus": self._eco_plus_level(),
        }

    async def _async_ensure_acs_circuit(self) -> None:
        """Re-enable ACS circuit if boiler mode left it disabled."""
        modo = boiler_mode(self._estado())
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
        await asyncio.sleep(LEAVE_PROGRAM_DELAY)

    async def _async_turn_acs_off(self) -> None:
        """Disable ACS without leaving the weekly program (modomanualacs unchanged)."""
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        if self._familia1:
            modo = boiler_mode(self._estado())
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
        self,
        hvac_mode: HVACMode,
        *,
        from_off: bool,
        preset: str | None = None,
    ) -> None:
        """Turn ACS on respecting remembered Manual/Programa."""
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        restore_preset = preset or self._remembered_preset()
        await self._async_ensure_acs_circuit()
        if restore_preset == _PRESET_PROGRAM and from_off:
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

    @callback
    def _async_write_cycle_done(self) -> None:
        self._clear_optimistic_if_synced()
        self.async_write_ha_state()

    @callback
    def _async_hvac_cycle_done(self, mode: HVACMode) -> None:
        if self._pending_hvac == mode:
            self._pending_hvac = None
        self._clear_optimistic_if_synced()
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        target = round_flow_setpoint(float(temperature))
        self._optimistic_target = target
        self.async_write_ha_state()
        try:
            async with self.coordinator.async_write_cycle(
                on_done=self._async_write_cycle_done,
                await_refresh=True,
            ):
                await self.coordinator.api.async_set_estado(
                    self.coordinator.boiler_id,
                    {"tempconsignacd": target},
                )
        except IConnectApiError as err:
            self._optimistic_target = None
            raise api_error(err) from err

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in (_PRESET_PROGRAM, _PRESET_MANUAL):
            return
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        self._optimistic_preset = preset_mode
        self.async_write_ha_state()
        try:
            async with self.coordinator.async_write_cycle(
                on_done=self._async_write_cycle_done,
                await_refresh=True,
            ):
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

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Off / Plus / Eco — restore remembered Manual/Programa when turning back on."""
        if hvac_mode not in _HVAC_PROFILES:
            return
        # Snapshot before waiting on the write lock (previous OFF may still be in flight).
        was_off = self._effective_is_off()
        if hvac_mode == HVACMode.OFF:
            self._refresh_acs_memory()
        remembered = self._remembered_preset()
        self._pending_hvac = hvac_mode
        try:
            async with self.coordinator.async_write_cycle(
                on_done=lambda: self._async_hvac_cycle_done(hvac_mode),
                await_refresh=True,
            ):
                # UI updates only after we own the cycle — avoids flashing stale
                # estado (e.g. still "on") when Eco is pressed during Off's refresh.
                self._optimistic_hvac = None
                self._optimistic_preset = None
                self.async_write_ha_state()
                if hvac_mode == HVACMode.OFF:
                    await self._async_turn_acs_off()
                else:
                    await self._async_restore_acs_on(
                        hvac_mode, from_off=was_off, preset=remembered
                    )
        except IConnectApiError as err:
            if self._pending_hvac == hvac_mode:
                self._pending_hvac = None
            self._optimistic_hvac = None
            self._optimistic_preset = None
            self.async_write_ha_state()
            raise api_error(err) from err
        except BaseException:
            if self._pending_hvac == hvac_mode:
                self._pending_hvac = None
            raise


class IConnectZoneClimate(CoordinatorEntity[IConnectCoordinator], ClimateEntity):
    """Heating: Off / Confort / Reduït + Manual / Programa."""

    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = list(_HVAC_PROFILES)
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
        self._pending_hvac: HVACMode | None = None
        self._saved_preset: str | None = None
        if zone_alias:
            self._attr_translation_key = "heating_named"
            self._attr_translation_placeholders = {"name": str(zone_alias)}
        else:
            self._attr_translation_key = _ZONE_TRANSLATION_KEYS[zone]

    @property
    def _api(self):
        return self.coordinator.api

    @property
    def _bid(self) -> str:
        return self.coordinator.boiler_id

    def _estado(self) -> dict[str, Any]:
        return self.coordinator.data.get("estado") or {}

    def _config(self) -> dict[str, Any]:
        return self.coordinator.data.get("config") or {}

    @property
    def _is_thermostat_mode(self) -> bool:
        return not truthy(self._config().get(self._fields["gestion_amb"]))

    @property
    def _in_program(self) -> bool:
        return not truthy(self._estado().get(self._fields["manual"]))

    def _modo_seleccion(self) -> str:
        return "termostato" if self._is_thermostat_mode else "temp"

    def _heating_off(self) -> bool:
        return boiler_mode(self._estado()) in (MODE_OFF, MODE_SUMMER)

    def _effective_is_off(self) -> bool:
        """Off for restore chaining — includes in-flight OFF before estado catches up."""
        if self._pending_hvac is not None:
            return self._pending_hvac == HVACMode.OFF
        if self._optimistic_hvac is not None:
            return self._optimistic_hvac == HVACMode.OFF
        return self._heating_off()

    def _mode_for_heating_on(self) -> int:
        return MODE_WINTER if acs_circuit_on(self._estado()) else MODE_HEATING_ONLY

    def _mode_for_heating_off(self) -> int:
        return MODE_SUMMER if acs_circuit_on(self._estado()) else MODE_OFF

    def _is_comfort(self) -> bool:
        key = self._fields["comfort" if self._in_program else "manual_comfort"]
        return truthy(self._estado().get(key))

    def _refresh_memory(self) -> None:
        self._saved_preset = (
            _PRESET_PROGRAM if self._in_program else _PRESET_MANUAL
        )

    def _remembered_preset(self) -> str:
        if self._saved_preset in (_PRESET_PROGRAM, _PRESET_MANUAL):
            return self._saved_preset
        return _PRESET_PROGRAM if self._in_program else _PRESET_MANUAL

    def _hvac_from_estado(self) -> HVACMode:
        if self._heating_off():
            return HVACMode.OFF
        return HVACMode.HEAT if self._is_comfort() else HVACMode.AUTO

    def _preset_from_estado(self) -> str | None:
        if self._heating_off():
            return self._remembered_preset()
        preset = _PRESET_PROGRAM if self._in_program else _PRESET_MANUAL
        self._saved_preset = preset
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
        if not self._heating_off():
            self._refresh_memory()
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
        if truthy(self._estado().get(self._fields["demand"])):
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
        f = self._fields
        return {
            "zone": self._zone,
            "thermostat_mode": self._is_thermostat_mode,
            "manual_mode": truthy(e.get(f["manual"])),
            "comfort": self._is_comfort(),
            "thermo_contact": truthy(e.get(f["thermo_contact"])),
            "flow_temperature": valid_temp(e.get(f["flow_current"]), lo=0, hi=95),
            "flow_setpoint": valid_temp(e.get(f["flow_target"]), lo=20, hi=90),
            "ambient_setpoint": valid_temp(e.get(f["target"]), lo=5, hi=40),
        }

    @callback
    def _async_write_cycle_done(self) -> None:
        self._clear_optimistic_if_synced()
        self.async_write_ha_state()

    @callback
    def _async_hvac_cycle_done(self, mode: HVACMode) -> None:
        if self._pending_hvac == mode:
            self._pending_hvac = None
        self._clear_optimistic_if_synced()
        self.async_write_ha_state()

    async def _async_write(self, coro: Any) -> None:
        try:
            async with self.coordinator.async_write_cycle(
                on_done=self._async_write_cycle_done,
                await_refresh=True,
            ):
                await coro
        except IConnectApiError as err:
            self._optimistic_hvac = None
            self._optimistic_preset = None
            raise api_error(err) from err

    async def _async_ensure_on(self) -> None:
        if self._heating_off():
            await self._api.async_set_operating_mode(
                self._bid, self._mode_for_heating_on()
            )

    async def _async_set_comfort(self, comfort: bool) -> None:
        """Manual Confort/Reduït — one setTempManual (caller must not be in program)."""
        await self._api.async_set_temp_manual(
            self._bid,
            self._zone,
            {"modoSeleccion": self._modo_seleccion(), "modoConfort": bool(comfort)},
        )

    async def _async_leave_program(self) -> None:
        if not self._in_program:
            return
        await self._api.async_set_modo_programa(
            self._bid,
            self._zone,
            {"programacion": False, "modoSeleccion": self._modo_seleccion()},
        )

    async def _async_enter_program(self) -> None:
        await self._api.async_set_modo_programa(
            self._bid,
            self._zone,
            {
                "programacion": heating_program_type(
                    self.coordinator.data.get("config_caldera") or {}
                ),
                "modoSeleccion": self._modo_seleccion(),
            },
        )

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None or self._is_thermostat_mode:
            return
        await self._async_write(
            self._api.async_set_temp_manual(
                self._bid,
                self._zone,
                {"modoSeleccion": "temp", "tempConsigna": float(temperature)},
            )
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in (_PRESET_PROGRAM, _PRESET_MANUAL):
            return
        self._optimistic_preset = preset_mode
        if preset_mode == _PRESET_PROGRAM:
            self._optimistic_hvac = None
        self.async_write_ha_state()
        try:
            async with self.coordinator.async_write_cycle(
                on_done=self._async_write_cycle_done,
                await_refresh=True,
            ):
                if self._heating_off():
                    await self._async_ensure_on()
                if preset_mode == _PRESET_PROGRAM:
                    await self._async_enter_program()
                else:
                    await self._async_leave_program()
        except IConnectApiError as err:
            self._optimistic_preset = None
            raise api_error(err) from err

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode not in _HVAC_PROFILES:
            return

        # Snapshot before waiting on the write lock (previous OFF may still be in flight).
        was_off = self._effective_is_off()
        if hvac_mode == HVACMode.OFF:
            self._refresh_memory()
        remembered = self._remembered_preset()
        comfort = hvac_mode == HVACMode.HEAT

        # In program, profile comes from the schedule — not from Confort/Reduït taps.
        if self._in_program and not was_off and hvac_mode != HVACMode.OFF:
            return

        self._pending_hvac = hvac_mode
        try:
            async with self.coordinator.async_write_cycle(
                on_done=lambda: self._async_hvac_cycle_done(hvac_mode),
                await_refresh=True,
            ):
                # UI updates only after we own the cycle — avoids flashing stale
                # estado when the next mode is pressed during the previous refresh.
                self._optimistic_hvac = None
                self._optimistic_preset = None
                self.async_write_ha_state()
                if hvac_mode == HVACMode.OFF:
                    await self._api.async_set_operating_mode(
                        self._bid, self._mode_for_heating_off()
                    )
                elif was_off:
                    await self._async_ensure_on()
                    if remembered == _PRESET_PROGRAM:
                        # Operating mode changes can clear modomanual* — re-enter.
                        await self._async_enter_program()
                    else:
                        # Need fresh estado before comfort write (still holds cycle lock).
                        await self.coordinator.async_refresh_after_write()
                        await self._async_set_comfort(comfort)
                else:
                    await self._async_ensure_on()
                    await self._async_set_comfort(comfort)
        except IConnectApiError as err:
            if self._pending_hvac == hvac_mode:
                self._pending_hvac = None
            self._optimistic_hvac = None
            self._optimistic_preset = None
            self.async_write_ha_state()
            raise api_error(err) from err
        except BaseException:
            if self._pending_hvac == hvac_mode:
                self._pending_hvac = None
            raise
