"""Shared device info for iConnect entities."""

from __future__ import annotations

from typing import Any

from .alarm_codes import device_model_name
from .const import CONF_BOILER_MODEL, DOMAIN
from .coordinator import IConnectCoordinator


def iconnect_device_info(coordinator: IConnectCoordinator) -> dict[str, Any]:
    model = coordinator.entry.data.get(CONF_BOILER_MODEL)
    return {
        "identifiers": {(DOMAIN, coordinator.boiler_id)},
        "name": coordinator.alias,
        "manufacturer": "Domusa Teknik",
        "model": device_model_name(model),
    }
