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
from homeassistant.exceptions import HomeAssistantError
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
# Domusa sentinel: weekly program active with no temporary MMP override.
_MMP_IDLE = 16777215

_ZONE_FIELDS = {
    ZONE_CD: {
        "gestion_amb": "modogestiontempambcd",
        "current": "tempambientecd",
        "target": "tempambienteconsignacd",
        "manual": "modomanualcd",
        "comfort": "modoconfortcd",
        "manual_comfort": "modomanualconfortcd",
        "mmp": "E_cManProg",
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
        "mmp": "E_cManProg1",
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
        "mmp": "E_cManProg2",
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


class _ClimateWriteMixin:
    """Shared write → refresh → clear optimistic for ACS and zone climates."""

    coordinator: IConnectCoordinator
    _optimistic_hvac: HVACMode | None
    _optimistic_preset: str | None

    def _clear_optimistic_if_synced(self) -> None:
        raise NotImplementedError

    async def _async_climate_write(self, coro: Any) -> None:
        try:
            await coro
        except IConnectApiError as err:
            self._optimistic_hvac = None
            self._optimistic_preset = None
            raise api_error(err) from err
        await self.coordinator.async_refresh_after_write()
        self._clear_optimistic_if_synced()
        self.async_write_ha_state()


class IConnectAcsClimate(
    _ClimateWriteMixin, CoordinatorEntity[IConnectCoordinator], ClimateEntity
):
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
        return not truthy(self._estado().get("modomanualacs"))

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
        if truthy(e.get("m_plusdx")):
            return 2
        if truthy(e.get("m_ecodx")):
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
        if self._optimistic_hvac is not None:
            if self._hvac_from_estado() == self._optimistic_hvac:
                self._optimistic_hvac = None
            elif (
                not self._acs_circuit_disabled()
                and self._in_program_from_estado()
            ):
                # Schedule owns Eco/Plus — drop stale Off→On optimistic (e.g. Plus
                # while the calendar restored Eco).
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
        return parse_flow_value(self._estado().get("tempconsignacd"))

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
        self, hvac_mode: HVACMode, *, from_off: bool
    ) -> None:
        """Turn ACS on respecting remembered Manual/Programa (minimal writes)."""
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        preset = self._remembered_preset()
        await self._async_ensure_acs_circuit()
        if from_off and preset == _PRESET_PROGRAM:
            await api.async_set_modo_programa(
                bid,
                ZONE_ACS,
                {"programacion": "ACS", "modoSeleccion": "termostato2"},
            )
            return
        # Manual Eco/Plus. Leave program only when wire still says program
        # (e.g. circuit was off while schedule stayed active).
        if from_off and self._in_program_from_estado():
            await self._async_leave_program_if_needed()
        level = 1 if hvac_mode == HVACMode.AUTO else 2
        await self._async_set_eco_plus(level)

    async def _async_set_eco_plus(self, level: int) -> None:
        """Manual Eco/Plus — minimal payload like the app (familia 1)."""
        await self.coordinator.api.async_set_temp_manual(
            self.coordinator.boiler_id,
            ZONE_ACS,
            {"modoSeleccion": "termostato2", "modoEcoPlus": level},
        )

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        target = round_flow_setpoint(float(temperature))
        self._optimistic_target = target
        self.async_write_ha_state()

        async def _body() -> None:
            await self.coordinator.api.async_set_estado(
                self.coordinator.boiler_id,
                {"tempconsignacd": target},
            )

        try:
            await self._async_climate_write(_body())
        except HomeAssistantError:
            self._optimistic_target = None
            raise
        if parse_flow_value(self._estado().get("tempconsignacd")) is not None:
            self._optimistic_target = None

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in (_PRESET_PROGRAM, _PRESET_MANUAL):
            return
        api = self.coordinator.api
        bid = self.coordinator.boiler_id
        self._optimistic_preset = preset_mode
        self.async_write_ha_state()

        async def _body() -> None:
            if preset_mode == _PRESET_PROGRAM:
                await self._async_ensure_acs_circuit()
                await api.async_set_modo_programa(
                    bid,
                    ZONE_ACS,
                    {"programacion": "ACS", "modoSeleccion": "termostato2"},
                )
            else:
                # Leave program, then lock current Eco/Plus into manual (same bits
                # as the schedule on familia 1, but setTempManual makes intent explicit).
                await self._async_ensure_acs_circuit()
                level = self._eco_plus_level()
                await self._async_leave_program_if_needed()
                if level in (1, 2):
                    await self._async_set_eco_plus(level)
                if level == 2:
                    self._optimistic_hvac = HVACMode.HEAT
                elif level == 1:
                    self._optimistic_hvac = HVACMode.AUTO

        await self._async_climate_write(_body())

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Off / Plus / Eco — restore remembered Manual/Programa when turning back on."""
        if hvac_mode not in _HVAC_PROFILES:
            return
        was_off = self._acs_is_off
        restore_program = was_off and self._remembered_preset() == _PRESET_PROGRAM
        if hvac_mode == HVACMode.OFF:
            self._refresh_acs_memory()
            self._optimistic_hvac = HVACMode.OFF
            self._optimistic_preset = self._remembered_preset()
        elif not was_off and self._in_program_from_estado():
            # Program schedule drives Eco/Plus — ignore profile taps (like the app).
            return
        elif restore_program:
            # Off→On with Program: calendar picks Eco/Plus — ignore Plus/Eco tap.
            self._optimistic_hvac = None
            self._optimistic_preset = _PRESET_PROGRAM
        else:
            self._optimistic_hvac = hvac_mode
            self._optimistic_preset = (
                self._remembered_preset() if was_off else _PRESET_MANUAL
            )
        self.async_write_ha_state()

        async def _body() -> None:
            if hvac_mode == HVACMode.OFF:
                await self._async_turn_acs_off()
            else:
                await self._async_restore_acs_on(hvac_mode, from_off=was_off)

        await self._async_climate_write(_body())


class IConnectZoneClimate(
    _ClimateWriteMixin, CoordinatorEntity[IConnectCoordinator], ClimateEntity
):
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

    def _mmp_seconds(self) -> int | None:
        """Countdown for temporary program override; None if MMP idle."""
        try:
            value = int(self._estado().get(self._fields["mmp"]))
        except (TypeError, ValueError):
            return None
        if value == _MMP_IDLE:
            return None
        return max(0, value)

    @property
    def _in_mmp(self) -> bool:
        """True while a temporary Confort/Reduït override is active (app hand+timer)."""
        return self._mmp_seconds() is not None

    def _modo_seleccion(self) -> str:
        return "termostato" if self._is_thermostat_mode else "temp"

    def _heating_off(self) -> bool:
        return boiler_mode(self._estado()) in (MODE_OFF, MODE_SUMMER)

    def _mode_for_heating_on(self) -> int:
        return MODE_WINTER if acs_circuit_on(self._estado()) else MODE_HEATING_ONLY

    def _mode_for_heating_off(self) -> int:
        return MODE_SUMMER if acs_circuit_on(self._estado()) else MODE_OFF

    def _is_comfort(self) -> bool:
        # Pure program → schedule flag; Manual / MMP → manual comfort flag.
        key = (
            self._fields["comfort"]
            if self._in_program and not self._in_mmp
            else self._fields["manual_comfort"]
        )
        return truthy(self._estado().get(key))

    def _refresh_memory(self) -> None:
        # MMP is a temporary Manual override on top of Program — remember Program.
        if self._in_program or self._in_mmp:
            self._saved_preset = _PRESET_PROGRAM
        else:
            self._saved_preset = _PRESET_MANUAL

    def _remembered_preset(self) -> str:
        if self._saved_preset in (_PRESET_PROGRAM, _PRESET_MANUAL):
            return self._saved_preset
        if self._in_program or self._in_mmp:
            return _PRESET_PROGRAM
        return _PRESET_MANUAL

    def _hvac_from_estado(self) -> HVACMode:
        if self._heating_off():
            return HVACMode.OFF
        return HVACMode.HEAT if self._is_comfort() else HVACMode.AUTO

    def _preset_from_estado(self) -> str | None:
        if self._heating_off():
            return self._remembered_preset()
        # MMP: API is Manual, but app UI still ties it to Program — expose Manual
        # (override) so the user can cancel by selecting Program again.
        preset = _PRESET_PROGRAM if self._in_program else _PRESET_MANUAL
        if not self._in_mmp:
            self._saved_preset = preset
        else:
            self._saved_preset = _PRESET_PROGRAM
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
        mmp = self._mmp_seconds()
        return {
            "zone": self._zone,
            "thermostat_mode": self._is_thermostat_mode,
            "manual_mode": truthy(e.get(f["manual"])),
            "comfort": self._is_comfort(),
            # Raw Domusa bits — useful when Manual and Programa disagree.
            "program_comfort": truthy(e.get(f["comfort"])),
            "manual_comfort": truthy(e.get(f["manual_comfort"])),
            "mmp_active": mmp is not None,
            "mmp_seconds": mmp,
            "thermo_contact": truthy(e.get(f["thermo_contact"])),
            "flow_temperature": valid_temp(e.get(f["flow_current"]), lo=0, hi=95),
            "flow_setpoint": valid_temp(e.get(f["flow_target"]), lo=20, hi=90),
            "ambient_setpoint": valid_temp(e.get(f["target"]), lo=5, hi=40),
        }

    async def _async_ensure_on(self) -> None:
        if self._heating_off():
            await self._api.async_set_operating_mode(
                self._bid, self._mode_for_heating_on()
            )

    async def _async_set_comfort(self, comfort: bool) -> None:
        """Confort/Reduït — Manual uses setTempManual; Program/MMP uses setTempMMP."""
        payload = {
            "modoSeleccion": self._modo_seleccion(),
            "modoConfort": bool(comfort),
        }
        if self._in_program or self._in_mmp:
            await self._api.async_set_temp_mmp(self._bid, self._zone, payload)
        else:
            await self._api.async_set_temp_manual(self._bid, self._zone, payload)

    async def _async_leave_program(self) -> None:
        """Switch to Manual and seed manual confort/temp from the active profile.

        Domusa ``setModoPrograma(false)`` only flips ``modomanual*``. It does
        **not** copy ``modoconfort*`` → ``modomanualconfort*``, so HA can show
        Confort while the schedule fringe (and often the app dial) was Reduït.
        """
        if not self._in_program and not self._in_mmp:
            return
        # Capture profile before the write — after leave, schedule bit may lag.
        if self._in_mmp:
            seed_comfort = truthy(self._estado().get(self._fields["manual_comfort"]))
        else:
            seed_comfort = truthy(self._estado().get(self._fields["comfort"]))
        seed_temp = valid_temp(
            self._estado().get(self._fields["target"]), lo=5, hi=40
        )
        await self._api.async_set_modo_programa(
            self._bid,
            self._zone,
            {"programacion": False, "modoSeleccion": self._modo_seleccion()},
        )
        await asyncio.sleep(LEAVE_PROGRAM_DELAY)
        if self._is_thermostat_mode:
            await self._api.async_set_temp_manual(
                self._bid,
                self._zone,
                {
                    "modoSeleccion": "termostato",
                    "modoConfort": bool(seed_comfort),
                },
            )
        elif seed_temp is not None:
            await self._api.async_set_temp_manual(
                self._bid,
                self._zone,
                {"modoSeleccion": "temp", "tempConsigna": float(seed_temp)},
            )
        self._optimistic_hvac = HVACMode.HEAT if seed_comfort else HVACMode.AUTO

    async def _async_enter_program(self) -> None:
        # Also cancels an active MMP (same as tapping the app timer X).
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
        payload = {
            "modoSeleccion": "temp",
            "tempConsigna": float(temperature),
        }
        if self._in_program or self._in_mmp:
            await self._async_climate_write(
                self._api.async_set_temp_mmp(self._bid, self._zone, payload)
            )
        else:
            await self._async_climate_write(
                self._api.async_set_temp_manual(self._bid, self._zone, payload)
            )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in (_PRESET_PROGRAM, _PRESET_MANUAL):
            return
        self._optimistic_preset = preset_mode
        if preset_mode == _PRESET_PROGRAM:
            self._optimistic_hvac = None
        self.async_write_ha_state()

        async def _body() -> None:
            if self._heating_off():
                await self._async_ensure_on()
            if preset_mode == _PRESET_PROGRAM:
                await self._async_enter_program()
            else:
                await self._async_leave_program()

        await self._async_climate_write(_body())

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode not in _HVAC_PROFILES:
            return

        if hvac_mode == HVACMode.OFF:
            self._refresh_memory()
            self._optimistic_hvac = HVACMode.OFF
            self._optimistic_preset = self._remembered_preset()
            self.async_write_ha_state()
            await self._async_climate_write(
                self._api.async_set_operating_mode(
                    self._bid, self._mode_for_heating_off()
                )
            )
            return

        was_off = self._heating_off()
        comfort = hvac_mode == HVACMode.HEAT
        use_mmp = (self._in_program or self._in_mmp) and not was_off
        restore_program = was_off and self._remembered_preset() == _PRESET_PROGRAM

        if not was_off and self._hvac_from_estado() == hvac_mode:
            return

        if restore_program:
            # Schedule owns Confort/Reduït — only re-enable heating.
            self._optimistic_hvac = None
            self._optimistic_preset = _PRESET_PROGRAM
        elif was_off:
            self._optimistic_hvac = hvac_mode
            self._optimistic_preset = _PRESET_MANUAL
        else:
            self._optimistic_hvac = hvac_mode
            self._optimistic_preset = _PRESET_MANUAL
            if use_mmp:
                self._saved_preset = _PRESET_PROGRAM
        self.async_write_ha_state()

        async def _body() -> None:
            await self._async_ensure_on()
            if not restore_program:
                await self._async_set_comfort(comfort)

        await self._async_climate_write(_body())
