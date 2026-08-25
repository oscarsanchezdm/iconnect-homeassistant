"""Shared helpers for Domusa iConnect entities."""

from __future__ import annotations

from typing import Any

from homeassistant.exceptions import HomeAssistantError

from .api import IConnectApiError
from .const import (
    FLOW_SETPOINT_MAX,
    FLOW_SETPOINT_MIN,
    FLOW_SETPOINT_STEP,
    MODE_HEATING_ONLY,
    MODE_OFF,
    MODE_SUMMER,
    MODE_WINTER,
)

# Brief pause after setModoPrograma before setTempManual (app does the same).
LEAVE_PROGRAM_DELAY = 0.8


def truthy(val: Any) -> bool:
    """Domusa frames use bool / 0-1 / string flags interchangeably."""
    return val in (True, 1, "1", "true")


def boiler_mode(estado: dict[str, Any] | None) -> int | None:
    """Parse modofunccaldera from an estado frame."""
    try:
        return int((estado or {}).get("modofunccaldera"))
    except (TypeError, ValueError):
        return None


def acs_circuit_on(estado: dict[str, Any] | None) -> bool:
    """ACS enabled (summer/winter), not heating-only / off."""
    return boiler_mode(estado) in (MODE_SUMMER, MODE_WINTER)


def round_flow_setpoint(value: float) -> float:
    """Clamp and round a flow setpoint to the Domusa 5 °C grid."""
    step = FLOW_SETPOINT_STEP
    rounded = round(float(value) / step) * step
    return max(FLOW_SETPOINT_MIN, min(FLOW_SETPOINT_MAX, rounded))


def parse_flow_value(raw: Any) -> float | None:
    """Parse a flow/ACS setpoint; treat 0 / -255 as unset."""
    try:
        if raw is None or float(raw) <= 0 or float(raw) == -255:
            return None
        return float(raw)
    except (TypeError, ValueError):
        return None


def valid_temp(
    val: Any, *, lo: float = -20.0, hi: float = 90.0
) -> float | None:
    """Parse a sensor temperature, filtering sentinels and out-of-range values."""
    try:
        if val is None:
            return None
        num = float(val)
        if num <= -40 or num == -255 or num < lo or num > hi:
            return None
        return num
    except (TypeError, ValueError):
        return None


def api_error(err: IConnectApiError) -> HomeAssistantError:
    """Map API errors to a user-facing HomeAssistantError."""
    if err.boiler_busy:
        return HomeAssistantError(
            "La caldera ha rebutjat l'ordre (554). Tanca l'app iConnect "
            "del mòbil i torna-ho a provar d'aquí uns segons."
        )
    return HomeAssistantError(f"Error iConnect: {err}")
