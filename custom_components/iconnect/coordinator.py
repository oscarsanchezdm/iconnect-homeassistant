"""DataUpdateCoordinator for iConnect."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import IConnectApi, IConnectApiError, IConnectAuthError
from .const import CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL, DOMAIN
from .energy import energy_for_day, local_day_timestamps, sum_energy_points
from .schedule_sync import IConnectScheduleSync

_LOGGER = logging.getLogger(__name__)

POST_WRITE_POLL_SECONDS = 20
# Initial attempt + 2 retries before giving up / falling back to last data
UPDATE_ATTEMPTS = 3
UPDATE_RETRY_DELAYS = (2.0, 4.0)
# After this many failed poll cycles, raise UpdateFailed → entities unavailable.
MAX_STALE_POLLS = 3
# Absolute cap even if poll interval is very long.
STALE_MAX_AGE = timedelta(minutes=30)
# Live data is GET estado only; config / counters / schedules / energy refresh slower.
AUX_REFRESH_SECONDS = 900


def get_scan_interval(entry: ConfigEntry) -> int:
    """Return configured poll interval in seconds."""
    return int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))


class IConnectCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll estado every cycle; refresh aux payloads on a longer interval."""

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
        self._last_aux_fetch: float = 0.0
        self._force_aux = True
        self._failed_polls = 0
        self._last_success_at: datetime | None = None
        # Serializes write + post-write refresh so the next command waits for
        # the previous cycle, while services can return after the API call.
        self._write_cycle_lock = asyncio.Lock()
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

    def request_aux_refresh(self) -> None:
        """Force config/contadores/configCaldera/energy on the next poll."""
        self._force_aux = True

    def _persist_tokens(self) -> None:
        """Save refreshed tokens to the config entry (survives restarts)."""
        entry = self.entry
        api = self.api
        if (
            api.access_token == entry.data.get("access_token")
            and api.refresh_token == entry.data.get("refresh_token")
        ):
            return
        self.hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                "access_token": api.access_token,
                "refresh_token": api.refresh_token,
            },
        )
        _LOGGER.debug("iConnect tokens desats a la config entry")

    async def _async_recover_auth(self, err: Exception) -> bool:
        """Force re-login after auth failures so polls recover without reload."""
        auth_err = isinstance(err, IConnectAuthError) or (
            isinstance(err, UpdateFailed) and "Auth error" in str(err)
        )
        if not auth_err:
            return False
        try:
            await self.api.async_login()
        except IConnectAuthError:
            _LOGGER.error("iConnect re-login failed: %s", err)
            return False
        self._persist_tokens()
        _LOGGER.info("iConnect sessió recuperada (re-login)")
        return True

    async def _async_update_data(self) -> dict[str, Any]:
        last_err: Exception | None = None
        for attempt in range(UPDATE_ATTEMPTS):
            try:
                data = await self._fetch_all()
                if self._failed_polls:
                    _LOGGER.info(
                        "iConnect poll recuperat després de %s cicles fallits",
                        self._failed_polls,
                    )
                return data
            except (IConnectAuthError, IConnectApiError, UpdateFailed) as err:
                last_err = err
                if attempt < UPDATE_ATTEMPTS - 1:
                    await self._async_recover_auth(err)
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

        # Short outages: keep last values (avoids history spikes). Long outages: fail
        # so HA marks entities unavailable instead of showing stale data forever.
        if self.data:
            self._failed_polls += 1
            stale_age = (
                dt_util.utcnow() - self._last_success_at
                if self._last_success_at
                else STALE_MAX_AGE + timedelta(seconds=1)
            )
            if (
                self._failed_polls >= MAX_STALE_POLLS
                or stale_age > STALE_MAX_AGE
            ):
                raise UpdateFailed(
                    f"iConnect sense dades des de fa {stale_age}. "
                    f"Últim error: {last_err}"
                ) from last_err
            _LOGGER.warning(
                "iConnect poll failed (%s/%s failed cycles, dades de fa %s): %s; "
                "mantenint últims valors",
                self._failed_polls,
                MAX_STALE_POLLS,
                stale_age,
                last_err,
            )
            return self.data

        raise UpdateFailed(f"iConnect poll failed: {last_err}") from last_err

    async def _fetch_all(self) -> dict[str, Any]:
        await self.api.async_ensure_auth()
        try:
            # Fast path: one GET per poll (live estado).
            estado = await self.api.async_get_estado(self.boiler_id)
        except IConnectAuthError as err:
            raise UpdateFailed(f"Auth error: {err}") from err
        except IConnectApiError as err:
            raise UpdateFailed(str(err)) from err

        if not estado:
            raise UpdateFailed("Empty estado response")

        self._persist_tokens()

        prev = self.data or {}
        config = prev.get("config") or {}
        contadores = prev.get("contadores") or {}
        config_caldera = prev.get("config_caldera") or {}
        energy = prev.get("energy") or {}

        now = time.monotonic()
        need_aux = (
            self._force_aux
            or not config
            or (now - self._last_aux_fetch) >= AUX_REFRESH_SECONDS
        )
        if need_aux:
            config, contadores, config_caldera, energy = await self._fetch_aux(
                config, contadores, config_caldera, energy
            )
            self._last_aux_fetch = now
            self._force_aux = False

        data = {
            "estado": estado or {},
            "config": config or {},
            "contadores": contadores or {},
            "config_caldera": config_caldera or {},
            "energy": energy or {},
        }

        if self.schedule_sync and config_caldera:
            try:
                await self.schedule_sync.async_sync_from_coordinator(config_caldera)
            except Exception:  # noqa: BLE001 — never fail poll because of schedule sync
                _LOGGER.exception("iConnect schedule sync failed")

        self._failed_polls = 0
        self._last_success_at = dt_util.utcnow()
        return data

    async def _fetch_aux(
        self,
        config: dict[str, Any],
        contadores: dict[str, Any],
        config_caldera: dict[str, Any],
        energy: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        """Fetch slowly-changing payloads (parallel)."""

        async def _safe(coro: Any, fallback: dict[str, Any]) -> dict[str, Any]:
            try:
                return await coro or fallback
            except IConnectApiError:
                return fallback

        async def _energy() -> dict[str, Any]:
            try:
                return await self._fetch_energy() or energy
            except IConnectApiError as err:
                _LOGGER.debug("Energy graph refresh skipped: %s", err)
                return energy

        return await asyncio.gather(
            _safe(self.api.async_get_config(self.boiler_id), config),
            _safe(self.api.async_get_contadores(self.boiler_id), contadores),
            _safe(self.api.async_get_config_caldera(self.boiler_id), config_caldera),
            _energy(),
        )

    async def _fetch_energy(self) -> dict[str, Any]:
        """Load yesterday totals (7d graph; hourly fallback). Today is unused — API empty."""
        yesterday = dt_util.now().date() - timedelta(days=1)
        series_7d = await self.api.async_get_grafico_cons(self.boiler_id, "7d")
        yesterday_totals = energy_for_day(series_7d, yesterday)
        if yesterday_totals is None:
            y_utc, y_local = local_day_timestamps(yesterday)
            series_y = await self.api.async_get_grafico_cons_dia(
                self.boiler_id, ts_dia_utc=y_utc, ts_dia_local=y_local
            )
            yesterday_totals = sum_energy_points(series_y)
            yesterday_totals["date"] = yesterday.isoformat()

        return {"yesterday": yesterday_totals}

    @asynccontextmanager
    async def async_write_cycle(
        self,
        *,
        refresh_aux: bool = False,
        on_done: Callable[[], None] | None = None,
        await_refresh: bool = False,
    ) -> AsyncIterator[None]:
        """Claim the write cycle, run the API call, then refresh.

        Usage::

            async with coordinator.async_write_cycle(on_done=...):
                await api.async_set_...()

        Waits for any previous write+refresh. On success, runs
        ``async_refresh_after_write`` (awaited if ``await_refresh``, else
        background so the service can return). The next caller always waits
        for that refresh. On error/cancel, releases without refreshing.
        """
        await self._write_cycle_lock.acquire()
        released = False
        try:
            yield
            if await_refresh:
                try:
                    await self.async_refresh_after_write(refresh_aux=refresh_aux)
                except Exception:  # noqa: BLE001 — never leave the lock held
                    _LOGGER.exception("iConnect post-write refresh failed")
                finally:
                    if on_done is not None:
                        try:
                            on_done()
                        except Exception:  # noqa: BLE001
                            _LOGGER.exception("iConnect write-cycle on_done failed")
                    self._write_cycle_lock.release()
                    released = True
            else:
                self.hass.async_create_background_task(
                    self._async_write_cycle_refresh(refresh_aux, on_done),
                    name=f"{DOMAIN}_{self.boiler_id}_write_cycle",
                )
                released = True  # background task owns the lock now
        finally:
            if not released:
                self._write_cycle_lock.release()

    async def _async_write_cycle_refresh(
        self,
        refresh_aux: bool,
        on_done: Callable[[], None] | None,
    ) -> None:
        try:
            await self.async_refresh_after_write(refresh_aux=refresh_aux)
        except Exception:  # noqa: BLE001 — never leave the lock held
            _LOGGER.exception("iConnect post-write refresh failed")
        finally:
            if on_done is not None:
                try:
                    on_done()
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("iConnect write-cycle on_done failed")
            self._write_cycle_lock.release()

    async def async_refresh_after_write(self, *, refresh_aux: bool = False) -> None:
        """Pull fresh data after a command (bounded polling, no write spam)."""
        if refresh_aux:
            self.request_aux_refresh()
        old_ts = (self.data.get("estado") or {}).get("unixtime") if self.data else None
        await self.async_request_refresh()
        saw_ack = False
        for _ in range(POST_WRITE_POLL_SECONDS):
            new_ts = (self.data.get("estado") or {}).get("unixtime")
            if new_ts and old_ts and new_ts > old_ts:
                if not saw_ack:
                    _LOGGER.debug(
                        "iConnect estado updated after write (unixtime %s -> %s)",
                        old_ts,
                        new_ts,
                    )
                    saw_ack = True
                    # One settle poll — ACS flags can lag unixtime slightly.
                    await asyncio.sleep(2)
                    await self.async_request_refresh()
                    self._persist_tokens()
                    return
            await asyncio.sleep(1)
            await self.async_request_refresh()
        _LOGGER.debug(
            "iConnect post-write poll finished without unixtime change (was %s)",
            old_ts,
        )
        self._persist_tokens()
