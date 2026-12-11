"""DataUpdateCoordinator for iConnect."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import IConnectApi, IConnectApiError, IConnectAuthError
from .const import (
    CONF_CONNECTION,
    CONF_SCAN_INTERVAL,
    CONNECTION_LOCAL_MQTT,
    DEFAULT_LOCAL_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .energy import (
    day_energy,
    empty_day_totals,
    local_day_timestamps,
    resolve_energy_tz,
)
from .mqtt_api import IConnectMqttApi
from .schedule_sync import IConnectScheduleSync

_LOGGER = logging.getLogger(__name__)


class IConnectStaleEstado(UpdateFailed):
    """Cloud returned estado whose unixtime is too old (boiler offline)."""


POST_WRITE_POLL_SECONDS = 12
POST_WRITE_SETTLE_SECONDS = 1.0
# Initial attempt + 2 retries before giving up / falling back to last data
UPDATE_ATTEMPTS = 3
UPDATE_RETRY_DELAYS = (2.0, 4.0)
# After this many failed poll cycles, raise UpdateFailed → entities unavailable.
MAX_STALE_POLLS = 3
# Absolute cap for API outages when we still soft-return last values.
STALE_MAX_AGE = timedelta(minutes=15)
# Cloud can keep serving the last estado while the boiler is offline (e.g. router
# reboot). Only flag unavailable after *we* keep seeing the same unixtime for
# this long (wall-clock age alone is unreliable — idle boilers update slowly).
STALE_ESTADO_AGE = timedelta(minutes=45)
# Live data is GET estado only; config / counters / schedules / energy refresh slower.
AUX_REFRESH_SECONDS = 900


def _estado_age(estado: dict[str, Any]) -> timedelta | None:
    """Age of estado.unixtime vs now, or None if missing/invalid."""
    raw = estado.get("unixtime")
    if raw is None:
        return None
    try:
        return dt_util.utcnow() - dt_util.utc_from_timestamp(float(raw))
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def get_scan_interval(entry: ConfigEntry) -> int:
    """Return configured poll interval in seconds."""
    default = (
        DEFAULT_LOCAL_SCAN_INTERVAL
        if entry.data.get(CONF_CONNECTION) == CONNECTION_LOCAL_MQTT
        else DEFAULT_SCAN_INTERVAL
    )
    return int(entry.options.get(CONF_SCAN_INTERVAL, default))


class IConnectCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll estado every cycle; refresh aux payloads on a longer interval."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: IConnectApi | IConnectMqttApi,
        boiler_id: str,
        alias: str | None = None,
        schedule_sync: IConnectScheduleSync | None = None,
        *,
        local_mqtt: bool = False,
    ) -> None:
        self.api = api
        self.boiler_id = boiler_id
        self.alias = alias or boiler_id
        self.entry = entry
        self.schedule_sync = schedule_sync
        self.local_mqtt = local_mqtt
        self._last_aux_fetch: float = 0.0
        self._force_aux = True
        self._failed_polls = 0
        self._last_seen_unixtime: Any = None
        self._unixtime_first_seen_at: datetime | None = None
        self._stale_warning_emitted = False
        self._last_success_at: datetime | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{boiler_id}",
            update_interval=timedelta(seconds=get_scan_interval(entry)),
        )

    async def async_mqtt_push(self) -> None:
        """Request a refresh when decoder topics update (avoid nested updates)."""
        if not self.local_mqtt:
            return
        self.hass.async_create_task(self.async_request_refresh())

    def set_update_interval(self, seconds: int) -> None:
        """Apply a new poll interval (from options)."""
        self.update_interval = timedelta(seconds=seconds)
        self.async_update_listeners()

    def request_aux_refresh(self) -> None:
        """Force config/contadores/configCaldera/energy on the next poll."""
        self._force_aux = True

    def _persist_tokens(self) -> None:
        """Save refreshed tokens to the config entry (survives restarts)."""
        if self.local_mqtt:
            return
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
            except (
                IConnectAuthError,
                IConnectApiError,
                UpdateFailed,
                TimeoutError,
            ) as err:
                if isinstance(err, IConnectStaleEstado):
                    raise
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

        # Brief blip: keep last values once. After that raise so HA shows unavailable
        # (returning self.data would mark the update as success and hide the outage).
        if self.data:
            self._failed_polls += 1
            stale_age = (
                dt_util.utcnow() - self._last_success_at
                if self._last_success_at
                else STALE_MAX_AGE + timedelta(seconds=1)
            )
            if self._failed_polls < MAX_STALE_POLLS and stale_age <= STALE_MAX_AGE:
                _LOGGER.warning(
                    "iConnect poll failed (%s/%s, dades de fa %s): %s; "
                    "mantenint últims valors un cicle",
                    self._failed_polls,
                    MAX_STALE_POLLS,
                    stale_age,
                    last_err,
                )
                return self.data
            _LOGGER.error(
                "iConnect sense dades des de fa %s — entitats no disponibles. "
                "Últim error: %s",
                stale_age,
                last_err,
            )
            raise UpdateFailed(
                f"iConnect sense dades des de fa {stale_age}. Últim error: {last_err}"
            ) from last_err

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

        if not self.local_mqtt:
            self._persist_tokens()
            self._check_estado_freshness(estado)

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
        if self.local_mqtt:
            # MQTT keeps config/contadores in memory — refresh every poll (cheap).
            try:
                config = await self.api.async_get_config(self.boiler_id) or config
            except IConnectApiError:
                pass
            try:
                contadores = (
                    await self.api.async_get_contadores(self.boiler_id) or contadores
                )
            except IConnectApiError:
                pass
            # No cloud energy graphs in local mode — keep 0s so sensors stay available.
            if not energy:
                tz_today = datetime.now().date()
                energy = {
                    "today": empty_day_totals(tz_today),
                    "yesterday": empty_day_totals(tz_today - timedelta(days=1)),
                }
            if need_aux:
                self._last_aux_fetch = now
                self._force_aux = False
        elif need_aux:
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

        if self.schedule_sync and config_caldera and not self.local_mqtt:
            try:
                await self.schedule_sync.async_sync_from_coordinator(config_caldera)
            except Exception:  # noqa: BLE001 — never fail poll because of schedule sync
                _LOGGER.exception("iConnect schedule sync failed")

        self._failed_polls = 0
        self._last_success_at = dt_util.utcnow()
        return data

    def _check_estado_freshness(self, estado: dict[str, Any]) -> None:
        """Detect frozen cloud cache by same unixtime across our polls.

        Do not use wall-clock age of unixtime alone: idle boilers often keep the
        same stamp for a while, and that caused a false unavailable right after
        reload (1st poll accepted, 2nd poll failed).
        """
        new_ts = estado.get("unixtime")
        now = dt_util.utcnow()

        if new_ts != self._last_seen_unixtime:
            self._last_seen_unixtime = new_ts
            self._unixtime_first_seen_at = now
            self._stale_warning_emitted = False
            return

        if self._unixtime_first_seen_at is None:
            self._unixtime_first_seen_at = now
            return

        frozen_for = now - self._unixtime_first_seen_at
        if frozen_for <= STALE_ESTADO_AGE:
            if (
                not self._stale_warning_emitted
                and frozen_for >= STALE_ESTADO_AGE / 2
            ):
                self._stale_warning_emitted = True
                _LOGGER.warning(
                    "iConnect mateix unixtime (%s) des de fa %s "
                    "(edat cloud %s) — possible caldera offline / sense xarxa",
                    new_ts,
                    frozen_for,
                    _estado_age(estado),
                )
            return

        if self.data is None:
            return

        msg = (
            f"Estat de la caldera congelat des de fa {frozen_for} "
            f"(unixtime={new_ts}, edat cloud={_estado_age(estado)}). "
            "Comprova Wi‑Fi / router."
        )
        _LOGGER.error("iConnect %s", msg)
        raise IConnectStaleEstado(msg)

    async def _fetch_aux(
        self,
        config: dict[str, Any],
        contadores: dict[str, Any],
        config_caldera: dict[str, Any],
        energy: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        """Fetch slowly-changing payloads (parallel; energy after configCaldera TZ)."""

        async def _get(
            coro: Any, fallback: dict[str, Any], *, log: str | None = None
        ) -> dict[str, Any]:
            try:
                return await coro or fallback
            except IConnectApiError as err:
                if log:
                    _LOGGER.debug("%s: %s", log, err)
                return fallback

        config, contadores, config_caldera = await asyncio.gather(
            _get(self.api.async_get_config(self.boiler_id), config),
            _get(self.api.async_get_contadores(self.boiler_id), contadores),
            _get(self.api.async_get_config_caldera(self.boiler_id), config_caldera),
        )
        energy = await _get(
            self._fetch_energy(config_caldera),
            energy,
            log="Energy graph refresh skipped",
        )
        return config, contadores, config_caldera, energy

    async def _fetch_energy(
        self, config_caldera: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Load today (hourly) + yesterday (from 7d) like the app consumption graphs."""
        tz = resolve_energy_tz(config_caldera)
        today = datetime.now(tz).date()
        yesterday = today - timedelta(days=1)
        ts_utc, ts_local = local_day_timestamps(today, tz)

        series_7d, series_today = await asyncio.gather(
            self.api.async_get_grafico_cons(self.boiler_id, "7d"),
            self.api.async_get_grafico_cons_dia(
                self.boiler_id, ts_dia_utc=ts_utc, ts_dia_local=ts_local
            ),
        )

        today_totals = day_energy(series_today, series_7d, today, tz) or empty_day_totals(
            today
        )
        yesterday_totals = day_energy(
            None, series_7d, yesterday, tz, before_ts=ts_local
        )
        if yesterday_totals is None:
            y_utc, y_local = local_day_timestamps(yesterday, tz)
            series_y = await self.api.async_get_grafico_cons_dia(
                self.boiler_id, ts_dia_utc=y_utc, ts_dia_local=y_local
            )
            yesterday_totals = day_energy(series_y, None, yesterday, tz) or empty_day_totals(
                yesterday
            )

        return {"today": today_totals, "yesterday": yesterday_totals}

    async def async_refresh_after_write(self, *, refresh_aux: bool = False) -> None:
        """Pull fresh data after a command (bounded polling, no write spam)."""
        if refresh_aux:
            self.request_aux_refresh()
        old_ts = (self.data or {}).get("estado", {}).get("unixtime")
        await self.async_request_refresh()
        for _ in range(POST_WRITE_POLL_SECONDS):
            new_ts = (self.data or {}).get("estado", {}).get("unixtime")
            if new_ts and old_ts and new_ts > old_ts:
                _LOGGER.debug(
                    "iConnect estado updated after write (unixtime %s -> %s)",
                    old_ts,
                    new_ts,
                )
                # Short settle — ACS flags can lag unixtime slightly.
                await asyncio.sleep(POST_WRITE_SETTLE_SECONDS)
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
