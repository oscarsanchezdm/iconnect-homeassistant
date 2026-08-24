"""DataUpdateCoordinator for iConnect."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import IConnectApi, IConnectApiError, IConnectAuthError
from .const import CONF_BOILER_ID, CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL, DOMAIN
from .schedule_sync import IConnectScheduleSync

_LOGGER = logging.getLogger(__name__)

POST_WRITE_POLL_SECONDS = 20
# Initial attempt + 2 retries before giving up / falling back to last data
UPDATE_ATTEMPTS = 3
UPDATE_RETRY_DELAYS = (2.0, 4.0)


def get_scan_interval(entry: ConfigEntry) -> int:
    """Return configured poll interval in seconds."""
    return int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))


class IConnectCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll estado / config / contadores for one boiler."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: IConnectApi,
        boiler_id: str,
        alias: str | None = None,
        schedule_sync: IConnectScheduleSync | None = None,
    ) -> None:
        self.api = api
        self.boiler_id = boiler_id
        self.alias = alias or boiler_id
        self.entry = entry
        self.schedule_sync = schedule_sync
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{boiler_id}",
            update_interval=timedelta(seconds=get_scan_interval(entry)),
        )

    def set_update_interval(self, seconds: int) -> None:
        """Apply a new poll interval (from options)."""
        self.update_interval = timedelta(seconds=seconds)
        self.async_update_listeners()

    async def _async_update_data(self) -> dict[str, Any]:
        last_err: Exception | None = None
        for attempt in range(UPDATE_ATTEMPTS):
            try:
                return await self._fetch_all()
            except (IConnectAuthError, IConnectApiError, UpdateFailed) as err:
                last_err = err
                if attempt < UPDATE_ATTEMPTS - 1:
                    delay = UPDATE_RETRY_DELAYS[
                        min(attempt, len(UPDATE_RETRY_DELAYS) - 1)
                    ]
                    _LOGGER.warning(
                        "iConnect poll failed (attempt %s/%s): %s — retry in %.0fs",
                        attempt + 1,
                        UPDATE_ATTEMPTS,
                        err,
                        delay,
                    )
                    await asyncio.sleep(delay)

        # Keep last good data so entities stay available (avoids history spikes)
        if self.data:
            _LOGGER.error(
                "iConnect poll failed after %s attempts (%s); "
                "keeping last known values",
                UPDATE_ATTEMPTS,
                last_err,
            )
            return self.data

        raise UpdateFailed(f"iConnect poll failed: {last_err}") from last_err

    async def _fetch_all(self) -> dict[str, Any]:
        try:
            estado = await self.api.async_get_estado(self.boiler_id)
            config = await self.api.async_get_config(self.boiler_id)
            try:
                contadores = await self.api.async_get_contadores(self.boiler_id)
            except IConnectApiError:
                contadores = (self.data or {}).get("contadores") or {}
            try:
                config_caldera = await self.api.async_get_config_caldera(
                    self.boiler_id
                )
            except IConnectApiError:
                config_caldera = (self.data or {}).get("config_caldera") or {}
        except IConnectAuthError as err:
            raise UpdateFailed(f"Auth error: {err}") from err
        except IConnectApiError as err:
            raise UpdateFailed(str(err)) from err

        if not estado:
            raise UpdateFailed("Empty estado response")

        data = {
            "estado": estado or {},
            "config": config or {},
            "contadores": contadores or {},
            "config_caldera": config_caldera or {},
            CONF_BOILER_ID: self.boiler_id,
            "alias": self.alias,
        }

        if self.schedule_sync and config_caldera:
            try:
                await self.schedule_sync.async_sync_from_coordinator(config_caldera)
            except Exception:  # noqa: BLE001 — never fail poll because of schedule sync
                _LOGGER.exception("iConnect schedule sync failed")

        return data

    async def async_refresh_after_write(self) -> None:
        """Pull fresh data right after a command and wait for boiler ack."""
        old_ts = (self.data.get("estado") or {}).get("unixtime") if self.data else None
        await self.async_request_refresh()
        for _ in range(POST_WRITE_POLL_SECONDS):
            new_ts = (self.data.get("estado") or {}).get("unixtime")
            if new_ts and old_ts and new_ts > old_ts:
                _LOGGER.debug(
                    "iConnect estado updated after write (unixtime %s -> %s)",
                    old_ts,
                    new_ts,
                )
                return
            await asyncio.sleep(1)
            await self.async_request_refresh()
        _LOGGER.debug(
            "iConnect post-write poll finished without unixtime change (was %s)",
            old_ts,
        )
